# File provenance ("Connections") — validation notes

Module: `analyser/features/connections_provenance.py` (UI `web/src/features/connections/ProvenancePage.tsx`,
route `/provenance`). The older item / entity / person graph (`analyser/features/connections.py`, `/connections`)
is unchanged.

## What it does
For one file (`GET /api/cases/{c}/connections/item/{id}`), one record (`…/connections/artifact/{id}`) or one
identifier (`…/connections/identifier?value=`) it builds a bounded graph (default 120 nodes, max 400; depth 1–2) of
everything in the case that refers to it, and a time-ordered "provenance story":

browser download (URL, browser) · Zone.Identifier ADS (ZoneId, HostUrl, ReferrerUrl) · history visits of the same
URL · LNK / Jump List (opened; volume label / serial / drive type) · RecentDocs / OpenSaveMRU · ShellBags (folder) ·
Prefetch (executed / file referenced) · Amcache (SHA-1) · BAM / UserAssist / SRUM · Recycle Bin · USN journal
(MFT entry + sequence) · copies with identical SHA-256 in any evidence · e-mail attachments (item tree) · chat media
(WhatsApp media SHA-256) / attachment names · Google Drive metadata (MD5) · USB devices (WPD name = LNK volume label,
USBSTOR serial, drive letters).

Identifiers: same e-mail / phone (exact after normalisation, or last 10 digits = medium), entity hits, comms,
person profiles holding the identifier, contact / account / call records that contain it (full-text, medium).

## Method — matching rules
Every edge carries exactly one rule and a confidence; nodes are never merged.

| rule | confidence | meaning |
|---|---|---|
| sha256 / sha1 / md5 / media_hash | high | identical hash |
| full_path | high (medium if >1 file of that evidence has the path) | path recorded in the record = file-system path, **same evidence only**, drive letter ignored, ASCII case-insensitive; `\VOLUME{…}` / `\Device\HarddiskVolumeN` prefixes removed |
| mft_reference | high (medium if the name differs) | USN record MFT entry+sequence = fs_meta, same evidence |
| parent_folder | medium | ShellBag path = folder holding the file |
| name_size | medium | same name (case-insensitive) and byte size, any evidence |
| name_only | low | name only (RecentDocs, USN name, chat attachment name) |
| url / recorded_field / zone_identifier / container | high | identical URL; value in the same record; the file's own ADS; item tree |
| usb_serial / volume_guid | high | same serial / GUID in registry records |
| volume_label | medium | LNK volume label = Windows Portable Devices friendly name |
| drive_letter | low | letters are reused |

Expansion to depth 2 continues only through high-confidence links, except that a shortcut / download record linked
by a medium rule still shows its own recorded facts (volume → USB device, URL), each with its own rule. Per record
type at most 12 matches are shown (flagged `truncated`).

Index: `conn_keys` (schema `analyser/core/schema_provenance.sql`) built at ingest finalise, incremental by artifact
id, full rebuild when records were removed / key version changed (`POST /provenance/rebuild`, job
`provenance_index`, audited `provenance.index`). If the index is missing or behind (older cases, read-only portable
cases), records are scanned live (first 250,000) and the response says so. Same data → same output (all orderings
have id tie-breakers).

Report: include option `connections: [item ids]` → Annex "File provenance (connections)"; the Reports page has an
item-ID field and the provenance page has "Add to report".

## Limits / needs real-data validation
- Path matching ignores the drive letter: on a multi-volume image two files can share a path (→ medium). Logical
  (folder) evidence has no original Windows path, so only name+size / hash rules apply to it.
- Volume serial numbers of image volumes are not exposed by the image engine, so an LNK on a removable volume is
  linked to a USB *device* only via the WPD name (medium) or drive letter (low); Partition/Diagnostic EVTX and
  EMDMgmt volume-serial records are not parsed yet.
- Zone.Identifier content is read from the indexed text, else the first 8 KB of the stream.
- Chat apps other than WhatsApp rarely record a media hash; their attachment links are name-only (low).
- Needs validation on real Windows 10/11 images (Chrome/Edge downloads + MOTW, LNK on USB sticks, Amcache) and on
  phone extractions with shared media.

Tests: `tests/test_connections_provenance.py` (the brief named `tests/test_connections.py`, which already exists
for the older graph), UI `tests/ui/connections.spec.js` (+ `connections_seed.py`).
