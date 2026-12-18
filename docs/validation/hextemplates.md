# Hex-viewer data-structure templates — validation notes

Modules: `analyser/core/hextemplates.py` (engine), `analyser/features/hextemplates.py` (API),
`analyser/data/hex_templates/*.json` (26 built-in templates), UI `web/src/features/hextemplates/` (Hex tab →
Templates). Tests: `tests/test_hextemplates.py`.

## What it does
X-Ways-style template view: pick a structure and an offset (defaults to the selected hex row); the bytes there are
decoded into named fields with absolute offset, size, value, raw bytes and notes. Clicking a field highlights its
bytes in the hex view. "Suggest" lists templates whose expected values (signatures) match at the offset.
Expected-value checks are shown per field (ok / ≠ expected); a banner states whether the structure matches.
**Read-only**: templates interpret bytes; nothing is written to the evidence or the case.

Built-ins: MBR, GPT header, GPT entry, NTFS boot sector, NTFS FILE record (walks the attribute chain),
$STANDARD_INFORMATION, $FILE_NAME, FAT12/16 and FAT32 boot sectors, exFAT boot sector, FAT 8.3 and LFN directory
entries, ext2/3/4 superblock and inode (with extent header/extents), SQLite header and b-tree page headers (leaf /
interior), JPEG marker segments, EXIF/TIFF IFD0 (II and MM), ZIP local / central / end-of-central-directory, PE/COFF
(DOS header, COFF, key optional-header fields, section table), APFS container superblock, F2FS superblock.

## Template format (data, not code)
JSON: `id`, `name`, `category`, `endian`, `max_size`, `fields`. Field types: u8…u64, i8…i64 (+`be`/`le`), ascii,
utf16le/be, bytes, guid, uuid, filetime, unix32, unix64ns, hfstime, fatdate, fattime, fatdatetime, chs, ipv4.
Options: `offset`, `size`, `expect`, `enum`, `flags`, `unit`, `hex`, `note`; repeated `group` (count/stride) and
chained `loop` (stride/until/max). Sizes, offsets and counts may be integer expressions over earlier fields
(`"{Name length}*2"`) evaluated by a small parser (no Python `eval`). User templates: JSON files in
`<data_dir>/hex_templates/` or "Add template…" in the panel (validated; cannot replace a built-in id; saves and
deletes are logged to `audit.jsonl` there).

## Method of validation
Decoded against real structures: NTFS boot sector and MFT entry 5 (dfvfs `ntfs.raw`), MBR / GPT (dfvfs), FAT12,
ext4 superblock, APFS NXSB (dfvfs), an SQLite database and its first leaf page made with Python's sqlite3, a ZIP
made with zipfile, a JPEG with EXIF made with Pillow, a hand-built PE32+ header, a hand-built FAT directory entry.
Truncated data, wrong signatures, unknown fields in expressions, non-positive loop strides and runaway loops are
reported per field instead of failing.

## Limits
* A template shows what the bytes *would mean* as that structure; matching signatures are a strong hint, not
  proof. NTFS fix-ups are not applied (the update sequence number is visible in the last 2 bytes of each sector).
* No conditional fields: variants are separate templates (FAT16 vs FAT32, EXIF II vs MM, SQLite leaf vs interior).
* Decodes up to the template's `max_size` (≤ 1 MiB) from the item's content (items listed from images read through
  the image as the hex view does).

## Needs real-data validation
Examiner review of the field labels against vendor documentation for each built-in, on real evidence samples.
