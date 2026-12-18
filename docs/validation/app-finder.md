# App Finder: decoding unknown app databases

**Status:** heuristic investigative aid. Tested on synthetic data only. **Not validated on real extractions yet.**
Engine `app-finder/1.0` (`analyser/extract/app_finder/`), feature `analyser/features/app_finder.py`,
tests `tests/test_app_finder.py`, corpus `tests/app_finder_corpus.py`.

## What it does

App Finder works like Cellebrite PA "App Genie" and AXIOM "Dynamic App Finder". Many apps on a phone have no
built-in parser. App Finder looks at every SQLite database that no built-in parser or custom artifact definition
has already decoded. It then proposes tables that look like:

| kind          | artifact written on accept           | appears in                                        |
|---------------|--------------------------------------|---------------------------------------------------|
| `chat`        | `chat.message` + comms (`chat`)      | Conversations, Timeline, comms graph, search      |
| `call`        | `phone.call` + comms (`call`)        | Timeline, comms graph, search                     |
| `contact`     | `contact`                            | Artifacts, search, entities                       |
| `location`    | `media.gps`                          | Locations / map, Timeline                         |
| `web`         | `web.visit`                          | Artifacts (web history), Timeline                 |
| `transaction` | `finance.transaction`                | Artifacts, Timeline                               |
| `other`       | `note` (dated free text, no people)  | Artifacts, Timeline, search                       |

A proposal is a **candidate**. It has a confidence score (0 to 1), a plain-language list of reasons, a field
mapping and up to 10 decoded sample rows. It is not evidence. Nothing is added to the case until the examiner
accepts it. The examiner can edit the mapping, preview the result, then accept or reject.

On accept, ordinary artifacts are written. Each one has:

- locator `appfinder:<candidate_id>:<rowid>`, or `appfinder:<candidate_id>:recovered-<artifact id>` for recovered
  rows
- `data.heuristic = true`, `candidate_id`, `mapping_hash` (SHA-256 of the canonical mapping JSON), `source_table`,
  `db_rowid`, the raw values of the mapped columns (`_raw`), the raw time value and the time basis
- a note saying the record was decoded by App Finder and should be verified against the source database

As an option, the accepted mapping can be saved as a custom artifact definition (`analyser/extract/custom`
format, kind `sqlite`). Later ingests then decode the same app automatically.

## Method

1. **Database selection.** A database is in scope if it is a SQLite item with `meta.parser` unset (no
   mobile / socials / Chromium / Firefox / phone-database parser claimed it) and no custom artifact definition has
   produced records from it. `-wal` / `-journal` / `-shm` files are not databases.
2. **Read-only access.** The item is copied to a private temporary file. If the case holds its `-wal` sibling
   (same logical folder), the WAL is applied to the copy with the same code ingest uses
   (`analyser/extract/sqlite_sidecars.prepare`). The copy is opened `mode=ro&immutable=1` with
   `PRAGMA query_only=1`. The evidence is never opened as a database.
3. **Tables.** Tables are taken from `sqlite_master` in name order. These are skipped, each with a recorded reason:
   - system tables: `android_metadata`, `sqlite_*`, `room_master_table`, Core Data `Z_PRIMARYKEY`, `Z_METADATA`
     and similar
   - virtual (FTS) tables and their shadow tables
   - tables with fewer than 2 rows. These are still used as join targets.
4. **Sampling.** The sample is deterministic and bounded: the first 200 rows, the last 200 rows, and 20 × 10 rows
   at evenly spaced rowids. There is no `RANDOM()`. A WITHOUT ROWID table is sampled from its first 400 rows.
   Classification is cached per distinct value, with at most 400 distinct values per column.
5. **Column profile.** Each column gets:
   - storage-class mix, null %, distinct ratio, text length statistics, the scripts used (Latin, Devanagari, other
     Indic, CJK, Arabic, Cyrillic) and JSON keys
   - the share of values carrying each classifier tag:
     - **times:** Unix s / ms / µs / ns, Cocoa s / ns, WebKit µs since 1601, FILETIME, ISO-8601, RFC 2822,
       dd/mm/yyyy, yyyy/mm/dd. A value only counts if it falls in the plausibility window 1995-01-01 to now + 1
       year. Cocoa values below 3×10⁷ (before 2002) are ignored so that small counters are not read as times.
     - **free text:** words and letter ratio. Unicode combining marks count as letters, so Devanagari and other
       Indic text is handled.
     - **identifiers:** names, phone numbers (Indian and E.164, through `entities.norm_phone`), e-mail, WhatsApp-style
       JIDs, UPI VPAs, URLs (with a separate flag for resource / API URLs), handles, UUIDs, hex ids
     - **coordinates:** decimal lat/lon with at least 4 decimals, and fixed-point integers ×10⁶ / ×10⁷
     - **other values:** booleans, money amounts, file paths and media extensions
     - **blobs:** JSON (with a light decode of a message-like key such as `text` or `body`), protobuf wire format,
       images, bplist
   - The time format of a column is the one under which at least 60 % of the non-zero values are plausible. Ties go
     to the format that gives the later median time.
6. **Foreign keys.** A column is a candidate foreign key if:
   - it is a declared FK, or
   - its name matches another table, for example `thread_id` → `threads`, `sender_id`/`uid`/`pid` → a people
     table, or `room_id`/`match_id` → a conversation table.

   For each candidate, up to 200 distinct sampled values are looked up in the referenced key (PK, unique id-like
   column or rowid). The FK is accepted when at least 80 % of the values are found (any overlap for a declared FK).
   The display columns of the referenced table are its best name column plus its best identifier column, or a
   title. A conversation table that itself points at a person is followed one more hop, so a 1:1 thread with no
   title shows the peer.
7. **Kind scores.** Additive rules, one set per kind. Each rule that fires adds or subtracts points and writes one
   reason. Examples:
   - chat: text column +0.42, time +0.18, sender +0.15, conversation +0.10, direction +0.08, table name +0.12
   - penalties: no time column, no people column, and cache / settings / analytics table names (−0.3)

   The best kind is proposed if it scores at least 0.45 (capped at 0.97).
8. **Direction.** Outgoing messages and calls are identified, in this order:
   1. A flag column such as `from_me`, `is_outgoing`, `out` or `originated` (0/1).
   2. Text values such as `outgoing`, `sent` or `missed`.
   3. Android-style 1/2(/3) type codes. This is **marked as an assumption**.
   4. An empty sender. This is **marked as an assumption**.
   5. A `users.is_self`-style flag on the referenced person row.

   A message with no direction is shown as incoming.
9. **App guess.** The package or bundle id comes from the path (`/data/data/<pkg>/`, `Android/data/<pkg>/`,
   `AppDomain-<bundle>`). It is shown as a reason ("path-based, not verified"), never as a claim.
10. **Recovered rows.** `db.recovered_record` artifacts of the same database and table (from the WAL / journal /
    free pages, see `mobile-plumbing.md`) are decoded with the same mapping and shown marked as recovered. On
    accept, they become separate `[recovered]` artifacts with `data.recovered = wal|journal|freelist|freespace`.

**Bounds:**

- 8 s time budget per database, with remaining tables reported as skipped
- 120 s for all databases in one ingest finalise; the rest are picked up by an on-demand run
- databases over 1 GiB and WALs over 256 MiB are not read
- referenced tables are read into memory up to 500,000 rows
- accept decodes at most 500,000 rows per table

**Determinism.** The same database gives the same candidates, reasons, mapping and sample (this is tested). The
only input that changes over time is the plausibility window's upper bound (now + 1 year). The engine version is
stored on every candidate.

## Measured results (synthetic corpus)

There are two sets of fictional app databases.

- **Tuning set:** 12 databases, 38 user tables. The rules were developed against this set.
  - real tables: an Indian loan app (users / loans / transactions), a betting app with chat, a regional messenger
    (users / threads / messages, ms times, Hindi / English / Tamil text, `is_self`), a Chinese-phone-style Core
    Data notes + chat store (Cocoa seconds), a VoIP call log, a location tracker (fixed-point ×10⁶ coordinates
    and decimal geofences), a browser-like history (WebKit µs), a Hinglish chat with JIDs and ISO text times, an
    SMS-backup app, and a dating app (JSON message blobs, WITHOUT ROWID, ISO `Z` times)
  - decoys: settings / key-value / feature-flag tables, analytics events and sessions, image and HTTP caches, a
    config table, sequence counters, a stickers lookup table
- **Hold-out set:** 9 databases, 18 tables. These were written after tuning and evaluated once before any further
  rule change:
  - a Telegram-like store (`out` flag)
  - a ride-hailing app (trips with coordinates and fares, saved places)
  - an iOS-style call recents table (Cocoa REAL, `originated` flag)
  - a UPI wallet (amounts in paise, VPAs)
  - a diary
  - a gallery media store with GPS
  - a forum (posts / comments)
  - Android WorkManager / ad-impression / crash-log decoys
  - a mail client table

Counting: a table is a TP when it is proposed with the right kind, or with a listed defensible alternative (the
forum `posts` table read as `other` instead of `web`, or ride `trips` as `transaction`). It is an FP when it is
proposed for a decoy or with the wrong kind, and an FN when a real table is not proposed. Field accuracy is the
share of truth fields (time column, text, sender / conversation, direction, number, lat / lon, amount, ...) mapped
to the right column, scored on TP tables.

| set                                    | tables | TP | FP | FN | TN | precision | recall | field accuracy  |
|----------------------------------------|-------:|---:|---:|---:|---:|----------:|-------:|-----------------|
| tuning (after tuning)                  | 38     | 20 | 0  | 0  | 18 | 1.00      | 1.00   | 1.00 (60/60)    |
| **hold-out, first blind run**          | 18     | 11 | 0  | 1  | 6  | **1.00**  | **0.92** | **0.88 (29/33)** |
| hold-out after the fixes below         | 18     | 12 | 0  | 0  | 6  | 1.00      | 1.00   | 1.00 (35/35)    |

The hold-out misses in the blind run led to these rule changes. After them, the hold-out set is **no longer
blind**.

- `saved_places`: named `lat` / `lng` columns with only 2 decimals were not accepted as coordinates. Named,
  in-range columns are now accepted.
- Telegram-like `messages_v2`: the `uid` column was not linked to `peers` (the id-token stripping lost "uid"), and
  the `out` flag was not recognised as a direction.
- iOS-style recents: the `originated` flag was not recognised.
- Forum `comments`: `post_id` was not recognised as the conversation.

The numbers show only that the rules work on schemas written by the same author. **Real-world precision will be
lower.** Treat every candidate as a lead and check the preview against the raw table before accepting.

**Regression found in review (UI agent, AF-2).** In `hchat.db` / `msgs`, the 0/1 `from_me` column was:

- proposed as the *sender*, and
- "joined" to `contacts.rowid`, because the values 0/1 matched the rowids.

As a result, incoming messages showed sender "0". The table-level numbers above did not catch this, because the
truth for that table did not list a sender.

Fixes:

- A 0/1 / true-false column, or a direction-flag name with at most 3 values, is now treated as a flag. It is never
  a foreign key or a party (sender / recipient / conversation / counterparty).
- When a join's referenced row has no identifier column, a join key that is itself an identifier (a JID or a phone
  number) is used.
- The evaluator now counts "direction flag read as a party" as a field error. Re-scored with that check, the
  pre-fix engine would have been at 60/61 on the tuning set.
- After the fix, all the numbers in the table above are unchanged.
- `test_decoding_details` has a regression test: in `hchat.db`, every incoming message's sender is a `+91…`
  number and every outgoing one is the device owner.

Confidence values seen:

- real tables: 0.57 to 0.97 (median about 0.9)
- decoys: all scored below the 0.45 threshold

**Performance.** Measured on this machine (4 shared cores), profiling only:

| database                                                  | time   | budget |
|-----------------------------------------------------------|--------|--------|
| 50 tables × 20,000 rows (1,000,000 rows), as tested        | 0.8 s  | < 10 s |
| 50 tables × 20,000 rows plus one 1,000,000-row table       | 0.94 s |        |

Sampling makes the cost depend on the number of tables, not on the number of rows. The row count itself (one
`count(*)` per table) is the only full scan, and it is bounded by the time budget.

## API and audit

The endpoints are listed in `analyser/features/app_finder.py` and follow the contract shared with the UI.

**Audit actions:**

- `app_finder.run`, `app_finder.run_done`
- `app_finder.accept`, with:
  - the kind detected and the kind accepted
  - both mapping hashes
  - `edited` and the full mapping when the examiner changed it
  - counts of artifacts, recovered rows and comms
  - what an earlier accept of the same candidate was replaced with
- `app_finder.reject`, with the reason
- `app_finder.definition_saved`

**Re-detection** keeps accepted and rejected decisions, and the examiner's mapping, as they are.

**Re-accepting a candidate** replaces its earlier artifacts. Artifacts that are bookmarked or starred are kept and
marked `[superseded]`.

**Rejecting an accepted candidate** removes its artifacts in the same way.

**Read-only cases:** GET requests and `POST .../preview` (computes only) are allowed. Accept, reject and run are
refused by the central guard.

**Reader edition:** run and accept are processing steps and are refused.

## UI

The App Finder page is route `/cases/:id/app-finder`. It was built by the UI agent (AF-2) against the
contract.

`GET /app-finder/candidates/{id}` also returns `tables: [{name, columns: [{name, type, pk}]}]` for the whole
database. The join editor uses it to offer every table and column.

UI test: `tests/ui/app_finder.spec.js`, 50/50 checks. It is seeded by `tests/ui/app_finder_seed.py`; re-seed
before re-running it.

## Limits and what needs real-data validation

- **Not validated on real extractions.** Before relying on it, run it on reference images (e.g. the NIST CFReDS
  Android / iOS images, Josh Hickman's public test images) and record precision and recall per app.
- **Rules, not learning.** Names in other languages (for example Chinese pinyin column names), obfuscated column
  names (`a`, `b`, `c` from ProGuard / R8) and encrypted databases (SQLCipher) give no or wrong proposals.
  - With obfuscated names, the column-name hints disappear, and with them the duration, amount, direction and
    sender rules.
  - Kind detection then depends on value patterns only (free text + time + identifiers). Expect lower recall.
- **One kind per table.** A table that holds several things, for example a ride with coordinates and a fare, gets
  its best-scoring kind only.
- **Timestamps.**
  - Seconds-since-1970 values from 1995 to 1996 overlap Cocoa seconds from 2026 to 2027. The tie goes to the later
    date.
  - FILETIME values overlap Cocoa nanoseconds from 2004 to 2005. The later date wins.
  - Times stored as local wall-clock text without an offset are read as UTC, and the artifact records
    `time_basis = local_assumed`. Set the mapping's `tz` if the app's zone is known.
- **Direction.** It is often an assumption: 1/2 type codes, or an empty sender meaning the owner. These cases are
  listed in the candidate's notes and must be checked in the preview.
- **Joins.** Joins are found from name hints plus value overlap. Small integer ids can overlap by chance; the
  examiner should check the join in the preview. Only one extra hop (conversation → peer) is followed.
- **Saved definitions.**
  - A definition saved from a candidate uses the custom-artifact format. There, built-in types are reserved, so
    non-chat kinds produce `custom.appfinder.<kind>` records instead of `phone.call`, `contact`, etc.
  - A definition's `match` rule uses the database file name plus the required tables and columns. A renamed
    database with the same schema is still found only if its name matches; edit the definition otherwise.
  - The database the candidate came from is marked as already scanned by the definition, so it is not decoded
    twice.
- **Ingest budget.** The finalise hook spends at most 120 s. On large phones, use the on-demand run to process the
  remaining databases. The summary endpoint reports how many databases were scanned.
- Set `CASE_ANALYSER_APP_FINDER=0` to skip detection during ingest.

## Reproducibility

Each candidate records:

- the engine version
- the item's SHA-256
- the sampling method
- the column profiles
- the reasons

Each accepted artifact records `mapping_hash`. The audit entry records the full mapping when it was edited. The
parameters are the module constants in `profile.py` (sample sizes), `detect.py` (threshold 0.45, FK overlap 0.8,
budgets) and `classifiers.py` (time window).
