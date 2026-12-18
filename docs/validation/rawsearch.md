# RAW search of disk images — validation notes

Feature: X-Ways / EnCase-style *physical / logical search* over the bytes of a disk image, independent of the
file-level index. Code: `analyser/image/rawscan.py` (engine), `analyser/image/rawscan_map.py` (hit attribution,
fragment junctions), `analyser/features/rawsearch.py` (API, job, storage, export, bookmark, carve-around-hit),
`analyser/core/schema_rawsearch.sql`, UI `web/src/features/rawsearch/` (route `raw-search`, More views + Tools menu).
Tests: `tests/test_rawsearch.py`.

## What it does

* **Scope** — `physical`: every byte of the media, plus the decrypted content of unlocked BitLocker / LUKS volumes
  (their media bytes are ciphertext). `areas`: per volume any of *Everything*, *Allocated* (volume minus unallocated
  clusters — file data, slack and file-system metadata), *Unallocated*, *File slack*; and *Outside partitions*
  (MBR gap, unpartitioned space, after the last partition). VSS stores are not searched.
* **Terms** (up to 200 per search)
  * text, encoded once per chosen encoding: ASCII/Latin-1, UTF-8, UTF-16LE, UTF-16BE. Hindi and other Indic scripts
    are searched as UTF-8 and/or UTF-16 (byte-exact; scripts without case have no case folding). A term that cannot
    be represented in an encoding is skipped for it and listed under "Not searched".
  * case-insensitive (default): ASCII letters are folded with `bytes.lower()` on buffer and needle and every
    candidate is verified with an exact per-character pattern (so non-letter bytes never match loosely); terms with
    non-ASCII cased letters (é/É …) use a per-character alternation pattern.
  * whole word: the character before / after the hit (decoded in the hit's encoding) must not be a letter, digit,
    `_` or combining mark.
  * GREP / regex: Python `re` syntax + POSIX classes (`[[:alpha:]]`, `[[:space:]]` …). ASCII/Latin-1 searches the
    raw bytes; UTF-8 / UTF-16 decode the buffer and search the text (so `[\u0900-\u097F]+` finds Devanagari).
  * hex with `??` wildcards (`4D 5A ?? 00`).
* **Chunking** — 16 MiB chunks, each read with the longest possible match (+8 bytes) of overlap, a hit is reported
  only when it *starts* inside the chunk / range: hits across chunk boundaries are found exactly once, and a term
  that starts in a file and runs into its slack (or from slack into the next file) is found when its first byte is
  in scope.
* **Fragmented files (logical search)** — a term split across two non-adjacent data runs of a file is invisible to
  any physical scan. After the scan, every junction between consecutive non-adjacent runs of every file (allocated
  and, where runs are known, deleted) is searched with `overlap` bytes on each side; such hits are flagged
  *Fragmented* and carry the file offset.
* **Attribution** (per volume, one file-system walk incl. deleted entries, cached per process):
  `file` (allocated data / ADS, with offset in the file), `resident` (inside the MFT record of a file — NTFS resident
  data, resident ADS), `deleted` (data runs of a deleted entry: NTFS runs of the unused MFT record; FAT contiguous
  assumption from the first cluster, exactly as the file view recovers it), `slack`, `fs` (directory entries incl.
  FAT long names, root directory, FAT tables, boot area, unused MFT records, ext journal and root directory, other
  allocated clusters no walked file claims), `unallocated`, `outside`, `encrypted` (ciphertext of a volume),
  `volume` (no readable file system). Precedence: directory entry > file > slack > deleted > fs > unallocated.
  Owners are matched to case items through `fs_meta` (volume id, file-system path, stream) when the image was
  processed.
* **Per hit** — media offset, sector (media offset // 512), volume + volume offset, location + description, owner,
  file offset, "continues into" (where the last byte lies when different), 48-byte previews, and the SHA-256 of the
  ±256-byte context. The preview pane re-reads ±256 bytes from the image and shows whether the context still hashes
  to the recorded value.
* **Actions** — open the owning item; *Bookmark hit* creates a finding on the owning item (or on the evidence root
  item when no indexed item owns the bytes) whose comment and provenance (`provenance.raw_hit`) record offsets,
  location, owner, image path and context hash; *Carve around hit* runs the carving signatures over a window
  (default 1 MiB before, 4 MiB after) and saves the window and every carved object that covers the hit under
  `<case>/exports/rawsearch/` with SHA-256; CSV / Excel export (with a source sheet: terms, scope, options, engine,
  filters; SHA-256 of the file in the audit log).
* **Job / audit** — runs as a `rawsearch` job (progress in bytes, cancel), in up to 4 worker processes over 64 MiB
  pieces (each worker reopens the image read-only; keys are passed in memory, never stored with the search).
  Audit actions: `rawsearch.start`, `rawsearch.run` (terms, scope, options, hits, bytes, seconds, engine, SHA-256
  over the ordered hit list), `rawsearch.cancel` / `rawsearch.fail`, `rawsearch.export`, `rawsearch.bookmark`
  (+ `finding.create`), `rawsearch.carve`, `rawsearch.delete`.
* **Determinism** — hits are de-duplicated and sorted (media offset, source, offset, term, encoding); a repeated
  search gives identical rows (tested), and `hits_sha256` in the audit record lets a reviewer compare two runs.

## Edition rules

A search stores its hits in case tables (`rawsearch_runs`, `rawsearch_hits`), so every POST of this feature
(search, validate, bookmark, carve, delete) is refused on read-only / portable cases by the default-deny guard —
nothing was added to `READ_ONLY_ALLOWED`, `tests/test_portable.py` needs no change. Listing searches, hits, the
context preview and CSV/Excel downloads are GETs and stay available. The free reader edition may search cases that
are not read-only (examination, not processing; same as keyword search).

## Ground truth

Synthetic MBR + FAT16 image built byte by byte in the test (no binary fixture): terms in a live file, file slack,
across a cluster boundary of a contiguous file, across the junction of a fragmented file (clusters 6 → 9), in a
deleted file, in unallocated clusters, in the partition gap and after the partition, UTF-16LE and Devanagari UTF-8,
whole-word decoys. Every expected media offset, location and owner is asserted; also area scopes, worker processes
= in-process result, cancel, chunk-boundary dedup, regex safety, and the API end to end (owner item ids, filters,
context verification, CSV / XLSX, bookmark, carve, audit, determinism, delete, read-only refusal).

### DFTT keyword-search images (dftt.sf.net #2 FAT, #3 NTFS, #4 ext3; GPL, used locally, not committed)

`test_dftt_keyword_images` runs when `DFTT_DIR` points at the folder with the unzipped images (`x-2-kwsrch-fat/…`). Case-sensitive literal, ASCII, physical
scope + fragment junctions:

| Image | Answer-key rows | Found at the listed sector/offset | Notes |
|---|---|---|---|
| #2 FAT | 13 standard strings | 13/13 | `1fragment1`, `2fragment sentence2` only via the fragment-junction pass. Key deviations: `1slack1` is listed as "file1.dat and file1.dat slack" — the bytes (sector 272 = cluster 3) belong to **file2.dat** and run into its slack, which is what we report; `2fragment sentence2` key offset 500 points at the two spaces before the string, the string starts at **502**. `SECOND` in the root directory is reported as the directory entry of `/second`. Regex variations 14–20 (POSIX classes) all match as described. |
| #3 NTFS | 15 rows | 15/15 | Resident strings attributed to their MFT record's file (`file-r-1.dat`, `file-r-3.dat` (ADS `here`), `dir-r-4` (ADS `there`)); the deleted resident `file-r-2.dat` as *deleted*; `$LogFile` copies as file `$LogFile`. `n-unalloc` (file-n-2.dat, deleted): its MFT record was re-used, so the bytes are reported as *unallocated* without owner (honest: the file system no longer links them). `n-frag`: the key says sector 8059/509; the string actually starts at **8058/509** (bytes verified) — found by the junction pass. |
| #4 ext3 | 7 rows | 7/7 | `first` in the root directory block (directory), twice in the journal (inode 8). `third` (deleted /file3): ext3 zeroes the block pointers of deleted inodes, so it is *unallocated*, no owner. `second` (fragmented) via the junction pass. |

## Performance (this VM: 4 vCPU shared with ~20 concurrent agents, load average ≈ 8; page-cached 768 MiB raw image)

| Terms | in-process | 2 workers | 4 workers |
|---|---|---|---|
| 3 literal, case-insensitive, ASCII + UTF-16LE (6 needles) | 199 MB/s | 214 MB/s | 189 MB/s |
| 3 literal × 4 encodings (incl. Devanagari) | 137 MB/s | 128 MB/s | 94 MB/s |
| 1 regex (phone number), Latin-1 | 76 MB/s | 108 MB/s | 174 MB/s |

Single-core literal search meets the > 150 MB/s target for a few terms. Each needle is a `bytes.find` pass
(~1.2–1.6 GB/s per pass) plus one `bytes.lower` for case-insensitive search, so the rate falls with the number of
term × encoding needles. Worker processes help CPU-bound regex searches; on this oversubscribed VM they did not help
literal searches — expect better scaling on an idle machine. E01 throughput is bounded by libewf decompression.
UTF-16 regex decodes each chunk twice (both alignments) and is the slowest form (~30 MB/s single core).

## Limits / needs real-data validation

* Python `re` has no timeout: patterns with nested unbounded repetition and back-references are refused, matches
  are capped at `max_len` (default 256 characters / bytes), and the job can be cancelled (workers are terminated).
  A pathological but accepted pattern can still be slow. (`google-re2` / `regex` were not added: no new dependency.)
* Compressed (NTFS LZNT1, ext4 inline / compressed) and encrypted-file (EFS) content is not decompressed: physical
  hits there are attributed to the file's clusters without a file offset; terms inside compressed data are not found.
* Fragment-junction search covers terms split across exactly one junction (terms shorter than a cluster). FAT
  deleted files assume contiguous clusters (same as the file view). Deleted ext3 files have no runs (zeroed).
* HFS+, APFS, F2FS: hits are attributed to *unallocated* / *allocated, not attributed* only (no block maps here).
* Hits per variant per 16 MiB chunk are capped at 20 000 (zero-filled / repetitive areas); the run's hit limit
  (default 100 000) truncates the list (flagged).
* Real-data validation still needed on: large NTFS volumes (walk time of the attribution map), E01 with read
  errors, BitLocker volumes, exFAT, GPT disks with many partitions.
