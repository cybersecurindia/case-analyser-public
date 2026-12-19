# NTFS listing from sequential $MFT reads (ntfs_mft.py)

Status: default NTFS walk since batch "fast scan" (Dec 2026). Fallback: `CA_NTFS_WALK=libfsntfs`.

## What it does

`analyser/image/filesystems/ntfs_mft.py` lists an NTFS volume by reading the `$MFT` front to back in large blocks
(16 MiB; the next block is read on a background thread while the current one is parsed) instead of walking the
directory tree folder by folder through libfsntfs.

* Pass 1 (one sequential read): every record is fixed up (update sequence array checked) and lightly parsed:
  header, `$STANDARD_INFORMATION`, `$FILE_NAME`, `$INDEX_ROOT $I30`, `$ATTRIBUTE_LIST`. Folders are parsed fully
  and kept; for every record only a few bytes are kept (sequence number, flags, best `$FILE_NAME` parent).
  Extension records are kept so base records with an `$ATTRIBUTE_LIST` (resident or non-resident) are merged in
  attribute-list order.
* Folders are emitted first, parent before child (depth first, siblings by upper-case name), using the
  `$FILE_NAME` links whose parent is an allocated folder with the matching sequence number (what the `$I30`
  indexes hold). DOS-only (8.3) names are not listed, as in libfsntfs.
* Pass 2 (second sequential read): allocated files in MFT order, one entry per non-DOS hard link.
* Deleted entries: exactly the libfsntfs-walk algorithm and order (ntfs.py `_deleted`): deleted folders sorted by
  depth, then deleted files in MFT order; parent resolution with the same sequence checks; unresolvable parents
  go to `[Orphaned files]`; a deleted path that collides (NTFS case-insensitive, using the volume's `$UpCase`)
  with a live entry or an earlier deleted entry gets ` (deleted #<mft>)`.
* Every `FileEntry` field is produced as in `NtfsFileSystem._make` (SI times -> created/modified/accessed/changed,
  FN times -> fn_*, `$FILE_NAME` chosen with the same ranking and parent preference, ids, attribute flags,
  streams = named `$DATA`, resident = resident or no data runs, notes, symbolic-link target = substitute name of
  an `IO_REPARSE_TAG_SYMLINK` reparse point). File content is still read through libfsntfs (unchanged).

Safety nets (nothing is written anywhere):

* per record: any record the parser does not fully understand (fixup mismatch, malformed attribute, missing
  `$STANDARD_INFORMATION`, unresolvable attribute list, invalid UTF-16 name, non-resident `$REPARSE_POINT`) is
  built with libfsntfs instead; counted in `fs.info["walk_stats"]["libfsntfs_records"]`;
* per volume: a failure before the first entry (boot sector / `$MFT` layout / root folder) switches the volume to
  the libfsntfs walk; a failure later finishes with the libfsntfs walk and skips entries already listed;
  `fs.info["walk"]` records which walk produced the listing (`mft`, `libfsntfs`, or
  `libfsntfs (MFT walk failed: ...)`).

Progress and cancel: pass 1 reads the whole `$MFT` before the first entry is yielded. On a multi-million-entry E01
that takes minutes. A caller can set `fs.on_walk_progress = fn(progress)` (passed on as `MftWalker.on_progress`). It
is called with `{phase, records, total, entries}` after every block of both sequential passes, every 256
attribute-list merges, after `$UpCase` and `$Secure` are loaded, and while deleted folders are read. The ingest
(`ImageIngestor.walk_progress_hook`, used in both listing modes) shows "Reading file table (MFT)… N of M records"
and checks for cancel there. Whatever the hook raises (the ingest's `Cancelled`) is marked
(`ntfs_mft.from_progress_hook`) and propagates: `NtfsFileSystem.walk` re-raises it instead of falling back to the
libfsntfs walk. Without a hook, the listing is identical (tested).

## Deliberate differences from the libfsntfs walk

1. **Order** of entries (see above). Ingest only needs parent-before-child, which holds.
2. **Owner SID** where libfsntfs cannot resolve it. libfsntfs (20260827) fails to look up security descriptors
   in `$Secure` when the `$SII` index is non-resident, which is the case on Windows-made volumes (both public
   Windows test volumes we have: dfvfs `vss.raw`, DFTT #3), so the old walk reported no owner. The MFT walk reads
   `$Secure:$SDS` once and maps security ids to descriptors, accepting a descriptor only when its stored hash
   matches the NTFS SD hash. Where libfsntfs does resolve the owner (per-file `$SECURITY_DESCRIPTOR`, resident
   `$SII`), both walks agree.
3. **64 KiB clusters**: on an ntfs-3g volume formatted with 64 KiB clusters libfsntfs listed only 54 of 411 live
   entries (large folders truncated to their first index node, no error). The MFT walk listed all 411, matching
   the read-only ntfs-3g mount listing exactly. (No such image is committed; see method.)

## Equivalence method

`tools/ntfs_walk_compare.py IMAGE` runs both walks and compares every entry keyed by (volume, path) on every
`FileEntry` field. Results (all: 0 entries only in one walk, 0 field differences except (2) above):

| Image | entries | notes |
|---|---:|---|
| dfvfs `ntfs.raw` (fixture) | 19 | |
| dfvfs `vss.raw` (fixture, Windows-made) | 35 | 34 owner SIDs resolved only by the MFT walk |
| `synth_mbr.raw` / `synth_mbr.E01` (fixtures) | 27 / 27 | |
| DFTT #3 `ntfs-img-kw-1.dd` | 26 | 23 owner SIDs resolved only by the MFT walk |
| DFTT #7 `7-ntfs-undel.dd` | 27 | deleted / orphaned entries |
| DFTT #10 disk + 3 partitions | 36 / 18 / 18 / 18 | |
| probe 1 (ntfs-3g; 4 KiB and 512 B clusters) | 412 / 412 | hard links (same and other folder), a file with 121 links (non-resident attribute list), ADS, DOS names, Interix symlink, Unicode names, deleted + reused records |
| probe 2 (ntfs-3g) | 79 | symlink / junction / WOF / cloud reparse points, deleted folders -> `[Orphaned files]`, `(deleted #n)` collisions incl. case-only collision |
| synthetic 1M image (ntfs-3g, 6 GiB, 19 `$MFT` fragments) | 999,741 | 57,853 folders, 93,383 deleted, 1,727 extra hard links, 1,873 ADS, 360 attribute-list records |

Live paths of probe 1, probe 2 and the 64 KiB probe were also compared with `find` on a read-only ntfs-3g mount:
identical (411 / 71 / 411).

DFTT reference validation (`tools/validate_reference.py`, datasets dftt-03-ntfs-keyword, dftt-07-ntfs-undelete,
dftt-10-ntfs-autodetect) gives identical test-case results and actual values with either walk (only the processing
time strings differ). `tools/validate.py --suites images`: PASS 103.

Unit tests: `tests/test_ntfs_mft.py` (fixture equivalence, parent-first order, $SDS owner lookup, whole-volume
and mid-walk fallback, torn record -> per-record fallback, data-run / SD-hash / reparse parsing, env switch).

## Speed (4-core shared VM, entries/s over the whole walk incl. deleted entries)

| Image | libfsntfs walk | MFT walk |
|---|---:|---:|
| 1M-entry NTFS, raw | 9,900 - 12,300 | 30,000 - 35,000 |
| same, E01 (project writer, zlib level 6, 525 MiB) | 3,000 (stopped after 180 s) | 19,600 |

On the E01 the `$MFT` (975 MiB) reads at ~133 MB/s (EWF decompression, single stream); pass 1 takes ~15 s, the
rest is parsing. Peak memory for 1M entries: ~330 MB RSS (libfsntfs walk: ~45 MB): folder records, 8 bytes per
listed path for collision checks, a 32 MiB cache of deleted records, read-ahead blocks.
The laptop reported ~380-550 entries/s with the libfsntfs walk on a 932 GB E01 on an external disk; the MFT
walk replaces the per-folder random reads with two sequential reads of the `$MFT`, so its rate there is bounded
by sequential E01 throughput and CPU, not by seek / chunk-decompression latency.

## Limits / needs real-data validation

* Validated on public and synthetic images only. Before relying on it for a case, run
  `tools/ntfs_walk_compare.py` on a real Windows E01 (expect differences only in owner SID and order).
* Volumes with non-512-byte fixup strides (4Kn sector media) are handled by the fixed 512-byte stride Windows uses;
  not tested on real 4Kn media.
* Records damaged in ways libfsntfs also cannot read are skipped as before (deleted) or, for allocated entries,
  are absent instead of appearing as `[unreadable entry n]`.
* `$MFT` whose own `$ATTRIBUTE_LIST` is non-resident -> whole-volume libfsntfs fallback.
