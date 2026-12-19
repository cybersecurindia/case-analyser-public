# Exception report: reconciliation of disk-image evidence

## Problem fixed
For every disk-image ingest the check "Bytes recorded at scan = bytes of source files in the manifest" differed.
The scan counter (`bytes_real`) counts file-system entries and carved / metadata-carved items, but the manifest side
also contained the virtual "[Unallocated clusters]" item of each volume (size = all unallocated runs; added by
`add_unalloc_item`, never counted by the scan) and alternate data streams (size only known once the stream is read).
Example from the field: scan 2,470,611 bytes vs manifest 50,078,451 bytes; the difference was the 47.6 MB virtual item.

## Method
* `analyser/ingest/scan_totals.py` defines item categories: file_system, ads, and the *derived* categories vss,
  recovered_object, unallocated, carved, slack, metacarved (a Python classifier and an SQL twin of it).
* The image ingest records per-category totals at scan time (`jobs.result.scan_totals`): file-system entries, ADS,
  VSS and recovered APFS objects as the walk adds them, the virtual unallocated item when it is created, and the
  carving group (carved + file slack + metadata carving) as what the file / byte counters gained beyond the walk.
  Resumed or re-walking jobs record the items already in the case at scan start as "carried over". Carve, refine and
  "process fully" jobs record incremental totals, added to those of the job that walked the image.
* The exception report (`analyser/features/exceptions.py`) excludes derived items from "source files", reconciles
  each derived category on its own line (SQL count/bytes vs per-item outcome classes), and compares the scan totals
  with the manifest category by category. ADS are counted but excluded from the byte check (sized when read; the
  note states how many and how many bytes). The PDF/XLSX explain each derived category.
* Jobs recorded before this change (no per-category totals) get one legacy byte check that excludes only the
  virtual unallocated items and ADS, with the exclusion stated in the note.
* Any real difference (altered size, missing item, changed count) still shows as DIFFERS.

## Tests
`tests/test_exceptions_image.py`: full and full_carve ingests of the synthetic image balance; on-demand carve job;
VSS; resumed scan; legacy job; deliberately altered counts / sizes are reported.

## Limits / needs real-data validation
* A file whose size changes when it is read (declared size vs bytes read) differs from its scan size and is reported.
* Carved / slack / metadata-carved items are compared as one group at scan level (they are added by separate
  modules); the manifest shows them separately.
* Validate on large real E01 images with VSS, carving and interrupted / resumed processing.
