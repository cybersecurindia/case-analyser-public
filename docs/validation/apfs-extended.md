# APFS: snapshots, recovered objects, unallocated space — validation notes

Modules: `analyser/image/filesystems/apfs.py`, `analyser/image/filesystems/apfs_raw.py` (built-in reader, pure
Python, read-only, **experimental**). Tests: `tests/test_apfs_extended.py`, `tests/apfs_synth.py` (synthetic
container builder), `tests/test_image_engine.py` (libfsapfs live tree on the dfvfs fixture).

## What it does
* **Live tree**: libfsapfs (unchanged behaviour), or the built-in reader when libfsapfs is missing or cannot open
  the container / a volume (unencrypted volumes only). FileVault volumes are unlocked with the case passwords; the
  unlocked libfsapfs volume handle is now kept and used (previously a fresh, locked handle was opened).
* **Snapshots**: the volume's snapshot-metadata tree lists snapshots (name, xid, create/change time). Each snapshot's
  copy of the volume superblock gives its file-system tree root, resolved through the volume object map at the
  snapshot xid. Every snapshot is listed as `/[APFS snapshots]/<name> (xid N)/…` with its own metadata and content
  (`extra.snapshot`, `extra.snapshot_xid`). At most `CASE_ANALYSER_APFS_MAX_SNAPSHOTS` (default 64, newest kept).
* **Recovered objects (best effort, investigative aid)** under `/[Recovered APFS objects]/xid <N>/<original path>`:
  1. *older checkpoints*: valid NX superblocks still in the checkpoint descriptor ring give older container object
     maps → older volume superblocks → older file-system trees. Their nodes are diffed against the current tree
     (copy-on-write: a node still mapped to the same physical block is unchanged and its subtree is skipped);
     inodes no longer present in the current tree are listed with the transaction id of that tree.
  2. *stale nodes in free space*: free blocks (space manager) are scanned, up to
     `CASE_ANALYSER_APFS_RECOVERY_SCAN_MB` (default 256 MiB, recorded in `fs.info.recovery`), for checksummed
     virtual file-system leaf nodes; in multi-volume containers a node is attributed to a volume only when its
     virtual oid is in that volume's object map.
  Original folder = parent ids resolved through the current tree (or other recovered directories); content is read
  from the file-extent records found with the inode; the note says whether those blocks are now allocated.
* **Unallocated space**: chunk-info blocks / bitmaps of the space manager (an ephemeral object located through the
  checkpoint map); reported once per container (first volume). **File slack** from extents (skipped on FileVault
  volumes, where it would be ciphertext).

## Method of validation
* Real Apple image (dfvfs `apfs.raw`, made by `newfs_apfs`, Apache-2.0): the built-in reader lists exactly the
  same paths, sizes and bytes as libfsapfs (case-insensitive hashed directory records, symlinks, empty files).
* Synthetic container (`tests/apfs_synth.py`, hand-built from Apple's *APFS Reference*, Fletcher-64 checksums,
  three checkpoints, a snapshot, a shared copy-on-write leaf, a stale node in free space). libfsapfs also opens it,
  so both readers are compared. Asserted: live tree and bytes; the snapshot shows the older version of a modified
  file and a file deleted later; recovered objects from checkpoint xid 4 / xid 3 and from the xid-1 stale node with
  correct paths and bytes; the shared leaf is never re-read; free blocks equal the builder's free set; slack offsets;
  locators re-open snapshot / recovered entries in a new process; output is deterministic.
* FileVault: dfvfs `apfs_encrypted.dmg` (Apache-2.0) is downloaded at test time (skipped offline) — locked without a
  password, readable with `apfs-TEST`, snapshots/recovery reported unavailable, no slack ranges.

## Limits (say so in reports)
* Software-encrypted (FileVault on Intel Macs without T2) metadata cannot be read by the built-in reader: no
  snapshots / recovered objects on those volumes. T2 / Apple-silicon images acquired logically are decrypted already.
* Built-in reader content: decmpfs types 1/3/4 (stored, zlib) are decoded; LZVN / LZFSE / LZBITMAP compressed files
  (common for system files) return the stored bytes (flagged) — libfsapfs handles them on the live tree.
* Sealed system volumes (macOS 11+) use a separate file-extent tree; snapshots of them are not decoded.
* Recovered objects depend on old checkpoints / nodes not yet overwritten; the descriptor ring usually holds only a
  few recent checkpoints. Extended attributes, hard-link siblings and resource forks are not recovered.
* Fusion drives (two devices) are not supported.

## Needs real-data validation
* Mac images with Time Machine local snapshots, deleted files and FileVault (password known).
* Timing of the free-space node scan on large containers; attribution in multi-volume containers.
