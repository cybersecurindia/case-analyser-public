# Deleted-data recovery parity: metadata carving, deleted-file status, signature analysis, Refine

Scope: how Case Analyser recovers deleted file-system entries from disk images, how it states whether a deleted
file's bytes are still its own, how it compares content type with extension, and how processing steps can be run
later. The comparison with X-Ways Forensics, EnCase and FTK describes the vendor features only at the level of
their public product documentation (feature names and what they do); no vendor material is copied.

Code: `analyser/image/metacarve.py`, `analyser/image/overwrite.py`, `analyser/extract/sigstatus.py`,
`analyser/ingest/recovery_ingest.py`, `analyser/features/recovery.py`, schema `analyser/core/schema_recovery.sql`,
UI `web/src/features/images/recovery.tsx`. Tests: `tests/test_recovery_parity.py`. Validation:
`validation/recovery_validation.py` (cases `IM-MC-*` in the images suite).

## Comparison

| Feature | X-Ways Forensics | EnCase | FTK | Case Analyser |
|---|---|---|---|---|
| Deleted entries still referenced by the file system (MFT entries marked free, FAT 0xE5 entries, exFAT not-in-use sets, ext deleted inodes) | Listed in the volume snapshot | Listed (deleted files) | Listed (deleted files) | Listed in place (`deleted=1`, `[Orphaned files]` when the parent is gone) - existing walk |
| Orphaned metadata records in unallocated space (MFT FILE records, directory entries) | "Particularly thorough file system data structure search" (Refine Volume Snapshot) | "Recover Folders" (FAT / NTFS) | "Meta Carve" option during processing | Metadata carving: NTFS FILE records (fixups verified, $SI/$FN/$DATA parsed), FAT orphan directory clusters (incl. LFN, `.`/`..` linking), exFAT entry sets (SetChecksum verified), ext4 journal inode copies; placed under `[Recovered by metadata carving]` with original names, sizes, times, source offset, confidence |
| NTFS $LogFile: earlier versions of MFT records / logged index entries | Shown by $LogFile-aware search / add-ons | Via scripts / third-party parsers | Not in standard processing | MFT records rebuilt from $LogFile (record images, CreateAttribute / UpdateMappingPairs / SetNewAttributeSizes replay, deallocation undo images): name, times, data runs of files whose MFT entry was reused; logged index entries as names |
| NTFS index ($I30) slack entries | Shown as recovered entries in the snapshot | Available via index-record parsing / scripts | Shown in index-buffer views | INDX records in unallocated space + slack of live directories' index blocks (names, $FILE_NAME times, size, parent; renamed-file evidence noted) |
| Content of recovered entries | From data runs / cluster chain when intact | From data runs / first cluster | From data runs | Resident data directly; non-resident via the record's data runs; FAT/exFAT contiguous from the first cluster (method recorded); ext from journal extents; valid-data-length honoured |
| FAT volume-label entries holding data (anomaly) | Listed | Listed | Listed | A label entry that records a cluster and size is listed as an entry with an anomaly note (content readable); all label entries recorded in the volume info |
| Fragmented deleted FAT files | Contiguous assumption | Contiguous assumption | Contiguous assumption | Contiguous assumption, but flagged `fragmentation_suspected` when the run crosses another entry's first cluster (or the cluster such a file most likely continued in) |
| Deleted vs. overwritten status | Deleted ("previously existing") status per file; cluster reuse assessed by the examiner | Deleted and overwritten indications per entry | Deleted status | `recovery_status`: recoverable, partially overwritten (% and byte ranges), overwritten, resident, no content, unknown - checked against $Bitmap / FAT / exFAT bitmap / ext block bitmaps |
| Overwritten bytes not presented as the deleted file | Examiner judgement | Examiner judgement (status shown) | Examiner judgement | Enforced: fully overwritten entries are listed with metadata only (not hashed, not extracted, reason recorded); partially overwritten ones carry the overwritten ranges in their note |
| File signature check (content type vs. extension) | File type verification with type statuses (e.g. confirmed, newly identified, mismatch detected) | Signature Analysis: Match, Alias, Bad Signature, Unknown | "Bad extension" file status | `sig_analysis`: match, alias, mismatch, newly identified, unknown signature, unknown, not applicable (text / empty / zero-filled); true type + extension shown; `items.ext_mismatch` kept |
| Signature-based file carving | File header signature search | File carving / Evidence Processor | Data carving | Existing carving engine (`analyser/image/carve`, see carving docs) |
| Hashing and known-file filtering | Hash computation + hash database matching | Hash analysis with hash libraries | KFF (Known File Filter) | MD5/SHA-1/SHA-256 at processing; Refine step hashes listed-only items; hash-set library matching incl. NSRL-style known-good sets |
| Running processing steps later on an evidence item or a selection | Refine Volume Snapshot | Evidence Processor (re-run modules) | Additional Analysis | Refine: deleted-file status, metadata carving, file carving, signature analysis, hashing, known-file matching, Windows artifact parsing; each idempotent, audited, run as a job, recorded with its settings in the exception report |
| Provenance of recovered data | Offsets in the snapshot / file properties | Offsets in the evidence | Offsets in the evidence | Volume + media byte offset of the structure, structure kind, validation performed, confidence, allocation source, method |

## Statuses

Signature analysis (`analyser/extract/sigstatus.py`):

| Status | Meaning |
|---|---|
| match | the extension is the canonical extension of the identified type |
| alias | a known alternative extension or the same format family (.jpe/.jfif for JPEG; .docm/.dotx for OOXML; OLE family) |
| mismatch | content is a different type than the extension claims ("bad signature") |
| newly_identified | no extension, or an extension this tool does not know; type identified from the content |
| unknown_signature | the extension claims a binary type but no known signature was found (damaged, encrypted, wiped or disguised) |
| unknown | no known signature and no binary type claimed |
| not_applicable | text formats (no signature), empty files, zero-filled content (content checked) |

Deleted-file status (`analyser/image/overwrite.py`): recoverable, partially_overwritten, overwritten,
fragmentation_suspected (FAT/exFAT), resident, no_content, unknown. The clusters examined are the entry's own data runs (NTFS, ext journal copy) or the contiguous
run from the first cluster (FAT; exFAT NoFatChain is contiguous by definition) - the method is stored with the
status.

## Validation (images suite, `IM-MC-*`)

Scenario built from `synth_mbr.raw` (ground truth written by the builder from the bytes it planted):

| Case | Volume | What is checked |
|---|---|---|
| IM-MC-P1 | NTFS | two MFT entries wiped from the MFT, earlier FILE-record copies in free clusters (non-resident + resident content sha256), two copies whose runs point at clusters now in use (fully / 80 %), orphan INDX record (renamed live file, duplicate live entry skipped, slack entry of a vanished file) |
| IM-MC-P5 | FAT16 | folder deleted recursively and its root entry reused: orphan directory clusters give names (LFN), sizes, contents; sub-folder linked via `.`/`..`; one cluster reallocated -> overwritten |
| IM-MC-P6 | exFAT | entry sets in free clusters: SetChecksum validated, recoverable content; deleted set pointing at an allocated cluster -> overwritten |
| IM-MC-P2 | ext4 | deleted inode with cleared extents; journal copy of its inode-table block gives size, times and content |
| IM-MC-INGEST | all | processing with metadata carving: items, provenance, hashes; overwritten content never hashed/extracted; signature analysis recorded |

Precision: on the unmodified fixture no metadata-carving result is reported for NTFS, FAT16, exFAT or FAT12
(`test_no_false_positives_on_clean_image`).

## Public reference images (DFTT, `tools/validate_reference.py`)

| Image | Result | Recovery-related checks |
|---|---|---|
| DFTT #3 NTFS keyword | PASS | deleted file-n-2.dat (MFT entry since reused) recovered from $LogFile with its data runs; keyword found in it |
| DFTT #4 ext3 keyword | PASS | deleted /file3 recovered from the journal copy of its inode (block map) with its name from the directory |
| DFTT #6 FAT undelete | 3 FAIL (documented) | the 3 fragmented deleted files give the publisher's "contiguous assumption" MD5, as other tools do; they are now flagged `fragmentation_suspected` with the reason (no metadata-only heuristic reproduces the true chains of all three, so content is not guessed) |
| DFTT #9 FAT volume label | PASS | data behind volume-label entries recovered (MD5 match), keyword found |

## Known limits

* NTFS: records whose $DATA continues in an attribute-list extension record are listed without content;
  NTFS-compressed data is not decompressed by metadata carving.
* NTFS $LogFile: only what the circular log still holds; records are replayed in LSN order without the restart
  area, so the most complete logged version is used (confidence medium).
* FAT: fragmentation flagging is a metadata indicator; a correctly recovered neighbour can be flagged too ("may").
* FAT: content of recovered entries assumes contiguous clusters (FAT chains are zeroed on delete); fragmented files
  are recovered only up to the first fragment boundary - shown by the method field and, where clusters are in use,
  by the overwritten status.
* ext: only inodes with an earlier copy in the journal get content; names come from directory-block gaps and journal
  copies of directory blocks and may be missing. ext2/3 block-map inodes are listed without content.
* HFS+ / APFS: no metadata carving (the walk's deleted-entry support applies).
* Metadata carving scans unallocated space by default; "whole volume" (thorough) re-reads allocated space and takes
  longer.
* Refine on a selection: metadata carving and file carving work on whole volumes, so they are offered for the whole
  evidence only; the hashing step hashes every not-yet-hashed item of the evidence (already hashed items are skipped).
* Known-file matching in Refine matches every set in the hash-set library; the automatic matching after processing
  keeps its configured categories.
* UI check: `tests/ui/recovery.spec.js` (seed with `tests/ui/recovery_seed.py`).
