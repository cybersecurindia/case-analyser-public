# Disk-image validation and file carving

Scope: the disk-image engine (`analyser/image/`), file carving (`analyser/image/carve/`,
`analyser/ingest/carve_ingest.py`) and SQLite deleted-record recovery. Runner: `validation/image_validation.py`
(test cases in the format of `validation/engine.py`, suite `images`). Tests: `tests/test_image_validation.py`,
`tests/test_carving.py`.

```
python validation/image_validation.py --out validation/reports     # image-validation-<UTC stamp>.json + .md
python validation/image_validation.py --no-ingest --workers 4       # engine-level only, carving in 4 processes
```
From the general suite: `from validation.image_validation import suite_images; suite_images(cases, work_dir)`
appends the test cases and returns the carving metrics. Run time is about 15 s.

## 1. Principle: the ground truth never comes from the code under test

| Truth source | Used for | How it is independent |
|---|---|---|
| `tests/fixtures/images/synth_truth.json` | synthetic MBR image (NTFS, ext4, FAT16, exFAT, FAT12), GPT/FAT32 image, the E01 of the MBR image | written by `build_synthetic.py` from the data it put on the disks with the operating system's own tools (ntfs-3g, mtools, exfat-fuse, debugfs, sfdisk, ewfacquire) |
| published dfVFS test data (commit in `tests/fixtures/images/README.md`) | ext2 in E01 / split E01 / VMDK / VHD / VHDX / QCOW2 / split raw, ext4, GPT, MBR, FAT12, HFS+, APFS, LUKS, BitLocker To Go | contents of `password.txt`, `another_file`, `a_file` and the directory layout produced by dfVFS' generation scripts |
| plain concatenation of `ext2.splitraw.000/.001` | media hash of every ext2 container, the MD5 stored in `ext2.E01` | ordinary file reads, no libyal library |
| libfsfat | FAT listings, sizes and contents (fat12 + three synthetic FAT volumes) | second implementation (the engine uses its own FAT parser) |
| libvsgpt | GPT partition offsets and sizes | second implementation (the engine uses its own GPT parser) |
| MBR/EBR parser in `image_validation.py` | MBR + extended partitions of `mbr.raw` and the synthetic image | separate code written for validation |
| NTFS specification | `$BadClus:$Bad`, `$Secure:$SDS` named streams | fixed by the file-system format |
| planted carving image (section 3) | carving recall / precision, partial detection, deduplication, SQLite recovery | generated files written at known offsets by the builder |

Every fixture is opened read-only; gzip fixtures are expanded into a work directory; the carving image is a copy.

## 2. What is compared (per image / volume)

| Aspect | Test id suffix | Method | Acceptance |
|---|---|---|---|
| File and directory listing | `-LIST` | `walk(include_deleted=True)` paths vs truth; extra paths other than file-system metadata (`$…`, `lost+found`, `[Orphaned files]` folder) are reported | no missing, no unexpected entry |
| Sizes / entry kinds | `-SIZE` | `FileEntry.size`, `is_dir` | all equal |
| Deleted / allocated / orphan flags | `-DEL` | `deleted`, `allocated`, `orphan` | all equal |
| Content sha256 (live and recoverable deleted files, symlink target, NTFS residency) | `-SHA` | sha256 of `FileEntry.open()` | all equal |
| Alternate data streams | `-ADS` | named streams + sha256 | all equal |
| Timestamps | `-TIME` | modified and accessed vs the builder's fixed time; NTFS/ext exact, FAT/exFAT within 2 s, FAT last-access as a date | all equal. Creation / change times are set by the operating system at build time and are not in the truth: their presence is checked (NTFS: $STANDARD_INFORMATION and $FILE_NAME) |
| Partition table, volume offsets and sizes, file-system types | `-PT`, `-FS`, `IM-PT-*`, `IM-DF-GPT` | engine volumes vs sfdisk layout / libvsgpt / independent MBR parser | all equal |
| Media size and hash | `-MEDIA`, `IM-DF-<container>` | `Image.size` + full read vs truth / concatenated split raw (containers that round the media size up, e.g. VHD geometry, must pad with zeros) | equal |
| Acquisition hashes | `-ACQ`, `IM-DF-EWF-ACQ` | MD5/SHA-1 stored in the EWF image vs hashes of the raw media computed outside the engine | equal |
| Verification result | `-VER` | `Image.hash_stream()` (the verification job's computation) vs truth and stored hashes | "match" |

### Maturity (stated in every affected test case)

| Component | Status | Meaning for the results |
|---|---|---|
| NTFS, FAT12/16/32, ext2/3/4, MBR, GPT, EWF, raw/split, VMDK, VHD/VHDX, QCOW2, BitLocker | stable | results are relied on; any failure blocks a release |
| exFAT, HFS+, LUKS, Volume Shadow Copies | beta | validated on the fixtures listed above only (small images, few files); review results on real cases |
| APFS | experimental | listing and contents of the dfVFS APFS image match; snapshots, encryption, clones and fusion containers are not validated. Results are informative and must be confirmed with another tool before being relied on |

Deleted-file recovery is validated for NTFS (deleted file, deleted folder + child, orphan), ext4 (deleted inode,
orphaned), FAT (8.3 + LFN deleted entries, contiguous-cluster assumption) and exFAT. Content of deleted files is
only as good as the unallocated clusters; the engine notes when contiguity was assumed.

## 3. Carving validation

### Planted image (`build_carving_image`)
A copy of `synth_mbr.raw`: the free space of p1 (NTFS), p5 (FAT16) and p6 (exFAT) is overwritten with seeded
random data (so leftovers of earlier test files cannot help), then the builder writes, at sector-aligned offsets
with random gaps:
* 15 intact files: JPEG ×3, PNG ×2, GIF, PDF ×3 (one with an incremental update = two `%%EOF`), DOCX, XLSX, ZIP,
  OLE2 `.doc`, SQLite (with deleted rows), multipart EML;
* 4 partially overwritten files ("deleted then overwritten partially"): JPEG, ZIP (central directory lost), PDF cut
  at 60 % and followed by noise, and a JPEG whose 5th cluster was reused by a PNG;
* 8 decoys: a valid signature followed by noise (JPEG, PDF, ZIP, PNG, SQLite, GIF, OLE2, e-mail header);
* 1 copy of an allocated file: the allocated `Photos/holiday photo 2023.jpg` on p5 is replaced by a real JPEG and
  the same bytes are planted in exFAT free space.

### Metrics and acceptance criteria
| Metric | Definition | Acceptance | Measured (this version) |
|---|---|---|---|
| Intact recall | intact plants carved at the planted offset, sha256 identical, validation `valid` / intact plants | ≥ 0.95 | 15/15 = 1.00 |
| Partial detection | partial plants carved with validation `partial`, carved bytes start with the intact original prefix, ≥ 50 % of it recovered | all | 4/4 |
| Precision | kept carved files (valid + partial) located at a planted offset / all kept | ≥ 0.90 and no decoy kept | 19/19 = 1.00, 0/8 decoys |
| Processing (`full_carve`) | items under `[Carved files]` named `Carved_<sector>[_<byte>].<ext>` (`[File slack]/Slack_…` for slack), carve metadata present, every intact plant in the case, a carved copy of an allocated file kept and marked `duplicate_of` | all | pass; 1 marked duplicate |
| SQLite record recovery | text of deleted rows found in recovered records of the carved database | ≥ 50 % (best effort) | 37/69 rows |

Throughput (in-process, sector-aligned scan, random data): about 1 GB/s signature scan; carving cost then depends
on the number of real hits. Worker processes split the free space into 64 MiB pieces.

### Carving method (what the examiner can state)
* Only unallocated space of each readable file system is scanned (`FileSystem.unallocated_ranges()`, decrypted
  content for BitLocker/LUKS); a volume without a readable file system is scanned whole; locked volumes are not.
  Slack space and space outside partitions are not scanned in this version.
* Headers are searched at 512-byte boundaries by default (files start at cluster boundaries); `alignment: 1`
  searches everywhere (slower, more false hits). E-mail header detection is only done at sector boundaries.
* Each candidate is followed with a format-aware carver: JPEG segment walk to EOI + Pillow decode; PNG chunk walk
  with CRC check to IEND; GIF block walk to the trailer + decode; PDF `%PDF` to the last `%%EOF` (incremental
  updates, `startxref` must point to a cross-reference); ZIP local headers → central directory → end record + CRC
  test of every member, DOCX/XLSX/PPTX/ODF/JAR/APK recognised from member names; OLE2 header + FAT → highest used
  sector + olefile parse (DOC/XLS/PPT/MSG recognised); SQLite page size × page count + `quick_check`; EML/MBOX
  RFC 5322 header block + text extent, closing MIME boundary; optional plain-text runs (size-capped).
* Result per file: offset (volume and media), length, method, validation `valid` / `partial` / `invalid`.
  `invalid` (signature without a parsable structure) is dropped unless `keep_invalid` is set. Carved data is
  contiguous from the header, except JPEGs reassembled by bifragment gap carving (see carving-engine.md).
* Carved files never get an original name or path (`Carved_<sector>[_<byte>].<ext>` under `[Carved files]`,
  `Slack_<sector>_<byte>.<ext>` under `[File slack]`); a carved file byte-identical to an allocated or deleted file
  of the same evidence is kept and marked `duplicate_of` (option `duplicates='skip'`: not added, counted as
  deduplicated). The image is only read.

### SQLite deleted-record recovery (best effort)
Raw page parsing (no SQLite library): table-leaf pages on the freelist (complete rows with row id), freeblocks in
live leaf pages (the first 4 bytes of a freed cell are overwritten by SQLite: the record header is re-synchronised
using the table's column count, the row id is usually lost and the record is marked `complete: false`), and the
unallocated gap of leaf pages. Rows identical to live rows are not reported. Rows moved or overwritten by b-tree
rebalancing, `VACUUM`, `secure_delete` or WAL checkpoints are not recoverable. Recovered rows are stored as
artifacts `sqlite.recovered_record` with `recovered: true`, source, page and byte offset; carved databases always,
live databases when carving is enabled.

## 4. Known limitations
* Fixture images are small (≤ 80 MB) with few files; large-volume behaviour is covered by performance tests, not
  by this ground truth.
* The ext and NTFS listings are cross-checked against builder truth only (no second NTFS/ext implementation is
  bundled); HFS+/APFS against the published dfVFS files only.
* Carving precision on real disks is lower than on the planted image (real free space contains many fragments of
  earlier files); partial files are flagged, never silently presented as complete.
