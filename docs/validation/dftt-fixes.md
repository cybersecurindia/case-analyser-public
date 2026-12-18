# Fixes from the DFTT reference run (partitions, unknown-binary strings, deleted FAT LFN)

Found by running the public DFTT images through `tools/validate_reference.py` (see `reference-datasets.md`).
Tests: `tests/test_dftt_fixes.py` (synthetic images only; the DFTT images are not committed).

## 1. MBR extended partitions (DFTT #1) - `analyser/image/volumes.py` `parse_mbr`
* Every entry of each EBR is read, not only the first two (DFTT #1 has a hand-made third entry).
* Data entries are relative to the EBR that holds them; link (extended) entries are relative to the start of the
  primary extended partition. Several links per EBR are followed; already-visited EBRs are skipped (loop guard,
  max 1024 EBRs). Logical volumes record `ebr_sector` / `ebr_entry` in their partition extra data.
* Result: all six FAT16 volumes of DFTT #1 at the published start sectors.

## 2. Strings of unidentified binary files (DFTT #2, #3, #4) - `analyse.py` + `formats/common.py all_strings`
* Files of category *Unknown* (no recognised signature) are indexed with **every** printable ASCII run and
  UTF-16LE (Latin) run of 4+ characters, in file order, without the de-noiser - like `strings -a` / `strings -el`
  and the raw-string indexing of X-Ways / EnCase / FTK. Previously the de-noiser dropped short strings (`first`)
  and trimmed digits from tokens (`1fragment1` -> `fragment`), so literal keywords present in the file were not found.
* Non-Latin UTF-16 runs (Indic, CJK, Cyrillic) are still de-noised (their byte pattern also matches random data).
* Limit: the first 32 MiB of the file is read and the text is capped at `max_text_chars` (5 M chars). Random binary
  data adds many short junk strings to the index for such files; this is the price of not missing a keyword.
* Identified formats that fall back to strings (OLE, registry, LNK, damaged documents) keep the de-noised strings.
* Keyword search remains over file content only: strings spanning two files, in slack or in unallocated space are
  out of scope of the indexed search (reported N/A by the harness).

## 3. Deleted FAT long file names (DFTT #2) - `analyser/image/filesystems/fat.py`
* A deleted LFN slot whose attribute byte was also cleared (0x00 instead of 0x0F) is recognised by its shape
  (type 0, first cluster 0, UTF-16 characters) instead of being listed as a file with a garbled name.
* For a deleted entry the LFN is used only if its checksum matches the 8.3 entry with the alias first character
  derived from the long name (the real first byte is lost to 0xE5); otherwise the 8.3 name with the `_` marker is
  kept. 8.3 entries containing control characters are never listed (allocated or deleted).

## Before / after (DFTT, 2026-12-18)
| Image | Before | After |
|---|---|---|
| #1 extended partitions | FAIL (4 of 6 volumes) | PASS (6 of 6) |
| #2 FAT keyword | FAIL 11, PASS 6, N/A 7 | PASS 17, N/A 7 |
| #3 NTFS keyword | FAIL 1 (n-unalloc) | PASS 12, N/A 6 |
| #4 ext3 keyword | FAIL 2 | FAIL 1 (`third` in deleted /file3: ext3 clears block pointers, content not recovered), PASS 5 |

## Needs real-data validation
Index size and processing time on large real disks with many unidentified binaries (pagefile-like blobs).
