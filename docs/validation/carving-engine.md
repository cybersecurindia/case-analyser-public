# Carving engine — slack, fragments, archives, system records, user signatures

Scope: `analyser/image/carve/{scanner,__init__,fragments,usersigs,carvers_misc}.py`,
`analyser/image/filesystems/*` (slack API), `analyser/ingest/carve_ingest.py`,
`analyser/extract/parsers/windows/ntfs_history.py`, `analyser/features/carving.py`, UI
`web/src/features/images/carving.tsx`. Tests: `tests/test_carving_engine.py` (+ `tests/test_carving.py`).
All test data is synthetic or the public sample files under `tests/fixtures/windows`.

## Coverage

| Type | Signature | End detection | Validation | Known limits |
|---|---|---|---|---|
| RAR4 | `Rar!\x1a\x07\x00` | block chain to ENDARC (0x7B) | every header CRC16 | no ENDARC (old archivers) → partial |
| RAR5 | `Rar!\x1a\x07\x01\x00` | header chain to end header (type 5) | every header CRC32 | encrypted headers (type 4) stop the walk → partial |
| 7z | `7z\xbc\xaf\x27\x1c` | 32 + next-header offset + size | start-header and next-header CRC32 | damaged next header → partial |
| GZIP | `1f 8b 08` | deflate stream end + 8-byte trailer, multi-member | CRC32 + ISIZE | damaged stream: end = last good 16 KiB chunk (partial) |
| BZIP2 | `BZh[1-9]1AY&SY` | end-of-stream marker (decompressor), multi-stream | block + combined CRCs | as GZIP |
| XZ | `FD 37 7A 58 5A 00` + flags CRC | stream end (decompressor) + footer `YZ` | block / index checks | stream padding after the footer not included |
| CAB | `MSCF\0\0\0\0` | `cbCabinet` | version, folder/file counts, CFFILE names | CFDATA checksums not verified |
| EVTX file | `ElfFile\0` | 4096 + chunk count × 64 KiB (+ following CRC-valid chunks) | header CRC, every chunk header + records CRC | dirty logs (header CRC bad) reported in detail |
| EVTX chunk | `ElfChnk\0` | 64 KiB | header + records CRC | parsed with an in-memory synthetic file header (content unchanged) |
| Registry hive | `regf` | 4096 + hive-bins size | base-block checksum, hbin chain, cell walk | |
| Orphan hive bins | `hbin` | consecutive bins with continuous offsets | cell sizes walk exactly to each bin end | not parseable as a hive (no base block) — stated |
| LNK | header 0x4C + CLSID | ID list / LinkInfo / strings / extra-data to terminal block | ShowCommand, FILETIMEs, block signatures, LNK parser | |
| Prefetch | `SCCA` at +4 | header file size | libscca parse, ASCII executable name | |
| Prefetch (Win10+) | `MAM\x04` | shortest length that decompresses (compressed size is not stored) | libscca parse | end can be a few bytes short of the original (stated) |
| $I record | `01/02 00×7` | v1 544 bytes; v2 28 + 2 × name length | FILETIME 2000–2100, drive/UNC path | resident $I files only carvable from old MFT clusters |
| SQLite WAL | `377f0682/3` | last frame of the current salt chain + older-generation frames | header + cumulative frame checksums | WAL replay is the mobile-plumbing agent's (`sqlite_sidecars.py`) |
| USN records | `02/03 00 00 00` at +4 | consecutive records (4 KiB page padding skipped) | length, version, name offset, FILETIME, reason bits, UTF-16 name | records must start at a sector boundary |
| JPEG (fragmented) | — (partial JPEG) | bifragment gap carving | every MCU entropy-decoded, restart markers in sequence, EOI, Pillow decode | 2 fragments only; sequential Huffman only; 2nd fragment after the 1st within 8 MiB, in carved space |
| JPEG MPO (core) | `FF D8 FF` | end of the last image in the APP2 MPF index | each listed image starts with SOI and ends with EOI | |
| JPEG motion photo (core) | `FF D8 FF` + XMP MotionPhoto / MicroVideo | appended MP4 (ISO-BMFF walk) included in the carved file, offset in detail | MP4 structure | video is not a separate item |
| PNG CgBI (core) | PNG signature + `CgBI` chunk | IEND | chunk CRCs (standard decoders cannot read CgBI) | |
| ext2/3 pointer blocks (any type) | first IND block at start + 12 blocks (consecutive block numbers, then zeros) | carver re-run on a view without IND / DIND blocks (each verified to point at the following data) | the type's own validation; exact media runs recorded | contiguous allocation only; triple-indirect not handled |
| PDF linearized (core) | `/Linearized … /L n` in the first object | n bytes (%%EOF at the declared end) | xref chain (carvers_docs.pdf_structure) | |
| File slack | — | slack range of each allocated file | carved objects as above; text: ASCII / UTF-16LE runs with words | NTFS resident / compressed / encrypted files have no cluster slack listed |
| User signatures | examiner hex with `??` | footer / max size / next header | header (and footer) match only — content not parsed (stated) | |

## Method notes
* Determinism: fragment recovery is bounded by operation counts (pairs tried, Huffman symbols decoded), never by
  time; the same image gives the same carved set (tested).
* Fragment validation: a candidate continuation cluster must look like JPEG scan data (every 0xFF followed by
  00 / FF / RSTn / EOI); the reassembled scan must decode every MCU, follow the restart sequence and end exactly at
  EOI; then Pillow decodes it. A decoy gap of another JPEG's scan data is rejected (tested).
* Slack: ranges are read directly (no 1 MiB block cache); objects cannot extend past the slack range; text items are
  the raw slack bytes (strings indexed by the extractor), named `Slack_<sector>_<byte>.slack`.
* Whole-volume mode: headers inside the logical data of allocated files are skipped (default); slack, metadata
  areas and free space are scanned.
* $LogFile: records accepted only when their LSN maps to the file offset they were read at; file-name operations
  (index add / delete, MFT record initialise / release) become `fs.logfile`; the artifact time is the newest
  $FILE_NAME time inside the record (the log stores no operation time — `time_basis`).
* $I30 slack: entries still present in the index (any node or `$INDEX_ROOT`) are not reported, so node-split
  leftovers are not mistaken for deleted names (tested on an mkntfs image; deletion simulated the NTFS way).

## Results (synthetic)
* `tests/test_carving_engine.py`: 37 tests — exact ends for 15 misc formats, 7z/CAB from real tools, truncated
  archives partial, 0 false positives on a 4 MiB decoy field with every misc magic, bifragment reassembly
  (with/without restart markers, decoy gap), slack on NTFS/ext4/FAT12/FAT16/exFAT, user signatures (all end modes),
  whole-volume scope, $LogFile and $I30, API end to end.

## Reference images (DFTT, real data, MD5-verified)
* DFTT #12 (ext2 indirect blocks): PASS 13, INFO 1 — all 10 files byte-identical (9 needed the pointer-block skip).
* DFTT #11 (FAT): 13 of 14 required files byte-identical (incl. the linearized PDF). `enterprise.wav` is carved as
  318,894 bytes = 8 + RIFF size (318,886, the pad byte of the odd data chunk included); the published file is 318,895
  bytes, i.e. it carries one byte beyond every length recorded in the file, so no structure-based carver can reproduce
  it — reported as a FAIL against the published MD5, not padded to match. `haxor2.jpg` (corrupted header) is
  informational.
