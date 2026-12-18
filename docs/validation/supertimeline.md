# Super timeline — validation notes

Module: `analyser/features/supertimeline.py`, schema `analyser/core/schema_supertimeline.sql`, UI
`web/src/features/connections/SuperTimelinePage.tsx` (route `/super-timeline`; linked from the Timeline page and
Tools menu). The existing Timeline page (items + artifacts, live queries) is unchanged.

## What it does
One chronological list of every timestamped event, materialised in `st_events` (indexed on time, type+time,
evidence+time):

| type | source | time basis note |
|---|---|---|
| fs.si | items ctime/mtime/atime + fs_meta.changed of disk-image files ($STANDARD_INFORMATION / inode); one row per distinct time with MACB letters | UTC on NTFS/ext4/APFS; FAT/exFAT are local time |
| fs.fn | fs_meta fn_* ($FILE_NAME) | set by the OS; $FN later than $SI can indicate time-stomping (aid) |
| fs.file | times of logical files / archive members | may reflect the copy, not the original |
| doc.time | items.doc_time (EXIF, document created …) with its time basis | device clock |
| email.sent | emails.sent_at | sender's clock |
| *artifact type* | every artifact with a ts (web, chats, calls, EVTX, USN, $LogFile, LNK, Prefetch, locations, app usage …), time basis from the record | per record (`ts_basis`, `time_basis`) |
| *artifact type* + sub | secondary times inside records: USB first install / last arrival / last removal, LNK target created / modified, download finished, Amcache file times | as recorded |

Alternate data streams are not repeated; folders are flagged and hidden by default.

API: `/supertimeline/summary`, `/events` (filters types / evidence / custodian / date window / `around` = event id or
time ± `minutes` / folders / deleted; keyset paging with cursors, count capped at 1,000,000), `/density` (year … minute
buckets, stacked by group, gaps = runs of ≥ max(3, n/50) empty buckets, spikes = count > median + 6·1.4826·MAD,
≥ 3× median and ≥ 10 — labelled statistical indicators), `/rebuild` (job, audited `supertimeline.build`), `/export`
(CSV: UTC + display-zone column, formula text neutralised, SHA-256 audited `export.supertimeline`; XLSX via
`xlsx_export` kind `supertimeline`). Report include option `supertimeline: true | {filters…, max_rows ≤ 5000}`.

Notes per evidence: evidence time zone setting, counts of local-unknown / assumed / detected times, events before
1980-01-01, events more than a day after the evidence was added; clock skew is stated as not measured.

## Build
At ingest finalise: incremental by item / artifact id; full rebuild when items or records were removed, evidence
time zones changed (derived UTC times change) or the event version changed. Measured on a 4-core shared VM:
200k image files + 200k records → 1,000,000 events in ~6 s; a ±5 min pivot query ~10 ms; type-filtered page 70 ms;
density over 1M events ~0.9 s.

## Limits / needs real-data validation
- Updates to existing item times (re-processing) are not detected by the count check; use Rebuild.
- FAT/exFAT local-time handling depends on the image engine (see docs/IMAGES.md); not re-checked here.
- Records whose parsers only keep one time keep only that one (secondary times exist for the types listed).
- Validate MACB merging and $FN times against X-Ways / plaso output on a real NTFS image; validate density
  thresholds on real cases (they are heuristics).

Tests: `tests/test_supertimeline.py`; UI `tests/ui/connections.spec.js`.
