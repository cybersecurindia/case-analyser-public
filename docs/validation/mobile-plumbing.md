# Mobile extraction plumbing: decoder context, SQLite sidecars, selective decoding

Scope: the shared machinery the mobile app decoders (analyser/extract/parsers/mobile) run on. The decoders themselves
are documented in their own `mobile-<area>.md` files.

Tests: `tests/test_mobile_plumbing.py` (synthetic data only: databases are built with Python's `sqlite3` in the test,
no real device data).

## 1. Decoder context (`Ctx`)

| Field | Source | Notes |
|---|---|---|
| `name` | item name as indexed | |
| `path` | `AnalyseOptions.logical_path`, set per task by `analyser/ingest/worker.py` from `task["logical_path"]` (`job._new_task`: the item's vpath without the `evN:` prefix) | e.g. `/data/data/com.whatsapp/databases/msgstore.db`; members of containers keep the container marker: `/extraction.zip!/data/data/...`. Match path *hints* with a substring / regex search, never by equality. `None` for direct `analyse()` callers. |
| `sidecars` | `AnalyseOptions.sidecars` | callable `sidecars("-wal" \| "-journal") -> opener \| None` (the sidecar's own bytes). The WAL is already applied to the connection a SQLite decoder receives. |
| `passwords` | `AnalyseOptions.passwords` = the evidence's password list (the same list the Signal / Office / archive parsers use) | |
| `apps` | ingest option `mobile_apps` | `None` = all decoders; else the set of decoder names allowed. `run_sqlite` / `run_file` skip the others. |

File-level hook: `analyse()` calls `parsers.mobile.run_file` for every non-container, non-SQLite, non-audio/video item
(after the UFDR check, before socials / takeout / windows), only when at least one file decoder is registered (and
allowed): the first 64 KiB are read as `head`. A file decoder's result is **additive**: the generic extraction still
runs (the item's own text stays indexed); `meta["text"]` from the decoder is appended to the item text, the rest of the
decoder meta is stored as `items.meta.mobile`, `items.meta.parser` = app. When a file decoder handles an item, the
socials / takeout / windows recognisers are not run for it.

## 2. SQLite `-wal` / `-journal` sidecars (`analyser/extract/sqlite_sidecars.py`)

### Linking (deterministic)
The ingest parent attaches a sidecar to its database's task, independent of processing order or worker:
* folder evidence and disk images: once over all top-level jobs before processing starts (`Ingestor.process`);
* container members (ZIP / TAR / UFDR ...): over the members of each container when they are queued (`_add_children`;
  also in the retry / re-process variant);
* re-process / resume: siblings already in the case are taken from the case store or their disk-image locator
  (`link_from_db`).
Rule: `X-wal` / `X-journal` is the sidecar of `X` when both have the same logical folder (same vpath apart from the
suffix). Temporary member files are hard-linked (or copied) so they survive the sibling's own clean-up and are deleted
when the database item has been handled.

### Applying the WAL
The database is always analysed from a private temporary copy (the evidence is never written). With a `-wal`:
the WAL is copied next to that copy and SQLite itself checkpoints it (`PRAGMA wal_checkpoint(FULL)`), so exactly the
frames SQLite would honour are applied: committed frames with matching salts and a valid checksum chain. Not applied
(and recorded in `items.meta.sqlite_sidecars.wal.status`): page size different from the database, database header not
in WAL mode (SQLite ignores the WAL then), no committed frame, unreadable WAL. Without sidecars the analysis is
byte-for-byte unchanged.

The rollback journal is **never applied** (a hot journal means an interrupted transaction; the database file is analysed
as found, which is what a forensic copy shows). Its page images are only mined.

### Mining (recovered records)
Records are recovered from:
| `data.recovered` | Source |
|---|---|
| `wal` | WAL frames that are not the applied page version: `superseded` (older committed versions), `uncommitted` (after the last commit frame), `old_generation` (left from an earlier WAL cycle: different salt), `invalid` (checksum chain broken), `not_applied` (WAL not applied at all); see `data.wal_frame_state`. |
| `journal` | page images in the rollback journal (pre-transaction page content), including persisted (`journal_mode=PERSIST`, zeroed magic) journals. |
| `freelist` | whole free pages of the (WAL-applied) database (`analyser/image/carve/sqlite_recover.py`). |
| `freespace` | freeblocks / unallocated area inside live pages (same module; values may be incomplete). |

Only table-leaf cells are parsed. A record is reported only when the same values are **not** in the live table (rowid
aliases ignored), and once. The table is the table that owns the page in the live database, else the only table with
that column count, else "unknown table". Schema rows (`sqlite_master`) are never reported.

Every recovered record is a separate artifact `db.recovered_record` (category Database) with `data.recovered`, `table`,
`rowid`, `values`, `complete`, the frame / journal record / page / byte offset (offset inside the sidecar file, or inside
the WAL-applied working copy for free pages), the sidecar name and a provenance `note`; the locator starts with
`sqlite-sidecar:<kind>:`. Recovered records are never merged into the live rows, the app decoders' output or the item
text. `items.meta.sqlite_sidecars` records, per sidecar: name, logical path, size, SHA-256, frame/page counts and states,
whether and how it was applied, and the number of recovered records per source.

Limits: sidecars > 1 GiB are not used; databases > 512 MiB are WAL-applied but not mined; overflow pages of recovered
cells are read from the live database (a long value of an old version can be wrong / incomplete when its overflow page
was reused; `complete` cannot detect that).

### Needs real-device validation
* WAL files from real Android (WhatsApp `msgstore.db-wal`, `mmssms.db-wal`) and iOS (`sms.db-wal`) extractions,
  including WAL files much larger than the database and multi-cycle WALs.
* Journals left by apps that use `journal_mode=TRUNCATE` / `PERSIST` on real devices.
* Extractions where the database and WAL are in different containers (e.g. split archives): only same-folder siblings
  are linked.

## 3. Selective decoding
Ingest option `mobile_apps` (Processor → Processing options → "Mobile app decoders": *Decode all apps* (default) /
*Decode only selected apps*). The list comes from `GET /api/process/mobile-decoders` (`parsers.mobile.decoders()`, one
entry per app name). The choice is stored with the evidence options (`evidence.add` audit), audited again when the
ingest runs (`ingest.mobile_decoders_limited`, with the text "Decoders limited to: …"), and printed in the processing
report (options section) and the exception report (note per evidence source). Files of apps that are not selected are
still indexed (text, tables, metadata) - only their app records are not decoded.

## 4. Speech-to-text / translation options
Processor → Processing options → "Speech & translation": checkboxes for the existing ingest options `transcribe` and
`translate` (default off). Both run in the ingest finalise step from the stored evidence options
(`analyser/features/transcripts.py on_ingest_finalise`, `analyser/features/translations.py on_ingest_finalise`), need
their offline models installed, and are slow.

## Validated (synthetic)
* WAL applied: committed rows only in the WAL appear in the tables / text; deleted and pre-update rows are recovered
  as `wal` / `superseded`; repeat runs give identical output.
* Uncommitted tail frame (checksums re-chained): not applied, its record recovered as `uncommitted`.
* WAL reused after a checkpoint: earlier-cycle frames reported as `old_generation`.
* Database header not in WAL mode: WAL not applied, all frames mined.
* Persisted rollback journal: the deleted row recovered as `journal`.
* Garbage sidecars: recorded as unusable, analysis unchanged.
* Ingest of a folder and of a ZIP member with `-wal` siblings (workers=0): sidecars linked, applied, recovered records
  stored, temporary copies removed; decoder context (path, passwords, sidecars) and the file hook checked with probe
  decoders; selective decoding audited and shown in the exception report.
