# F2FS reader (Android userdata) — validation notes

Module: `analyser/image/filesystems/f2fs.py` (pure Python, read-only, **experimental**). Tests: `tests/test_f2fs.py`.

## What it does
* Detects F2FS by the superblock magic `0xF2F52010` at byte 1024 (first or second superblock copy) on a whole image
  or inside a partition (GPT `userdata` partitions of Android full-file-system raw images).
* Picks the newest **valid checkpoint pack** (CRC-32 seeded with the F2FS magic, header version = footer version),
  loads the **NAT and SIT journals** from its summary blocks (compact and normal layouts), selects the current copy
  of each NAT/SIT block through the checkpoint's version bitmaps (incl. `CP_LARGE_NAT_BITMAP` and `cp_payload`).
* Walks the tree from the root inode: regular and inline dentries (bitmap + 11-byte entries + 8-byte name slots),
  inode fields (mode, uid/gid, links, size, atime/ctime/mtime, crtime with `extra_attr`), inline data,
  `i_addr` + direct / indirect / double-indirect node addressing, flexible inline-xattr reserve, symlinks.
* **Deleted entries (best effort, investigative aid)**:
  1. stale inode blocks: blocks whose SIT valid bit is clear in *node* segments are scanned for inode node blocks
     (footer nid = ino, offset 0, plausible mode). F2FS inodes store their own name (`i_name`) and parent (`i_pino`),
     so a recovered inode is listed in its original folder (or `[Orphaned files]`), `deleted=True`. When the newest
     version was truncated, the newest older version of the same generation with data is used (noted). A nid reused
     by a live file still yields the older generation's stale inode (noted).
  2. cleared dentry slots: a slot whose bitmap bit is cleared but whose name hashes to the stored f2fs dentry hash
     (TEA, as fs/f2fs/hash.c) confirms the name/folder; without a recovered inode the name is listed as a
     name-only virtual entry.
  Each recovered file's note says how many of its data blocks are now allocated to other data.
* Unallocated space: main-area blocks whose SIT valid bit is clear; file slack: tail of the last block.

## Method of validation
* Images are made at test time with f2fs-tools 1.16 (`mkfs.f2fs`, `sload.f2fs`) — default features and Android-like
  features (`extra_attr, inode_checksum, sb_checksum, flexible_inline_xattr, inode_crtime, quota, verity`).
  Every file's SHA-256 equals the source file; the dentry hash of every live entry equals the stored hash.
* The Linux kernel driver is not available in the sandbox, so deletion is simulated at the metadata level exactly as
  F2FS records it (dentry bit cleared, NAT entry zeroed, SIT valid bits cleared); recovery returns the original
  bytes, path and inode number, and the freed blocks are reported as unallocated.
* Found during validation: `sload.f2fs` 1.16 ignores the flexible inline-xattr reserve when writing files larger than
  867 blocks (its own `dump.f2fs` reads those files back differently from the source). The reader follows the
  kernel / `dump.f2fs` layout; the test skips content comparison for such files on that feature set.
* f2fs-tools are a test-time external tool only (GPL-2.0; not linked, not shipped). Without them the image tests are
  skipped; the unit tests (hash, dentry slots, CRC, detection) always run.

## Limits (say so in reports)
* **File-based encryption** (Android 7+ FBE, default on modern phones): names are shown hex-encoded (`[enc]…`) and
  content is ciphertext — keys live in the device's TEE. Most userdata images from modern phones are FBE.
* F2FS **compression** (clusters) is not decoded (content returned as stored, flagged). Casefolded names are not
  hash-validated (accepted on plausibility). Multi-device volumes, zoned devices, Android **sparse** images
  (`simg2img` first) and roll-forward recovery of fsync'd-but-not-checkpointed nodes are not handled.
* Deleted recovery depends on stale node blocks surviving garbage collection; data blocks may be reused (the note
  says how many are currently allocated). Treat recovered entries as leads; verify bytes.

## Needs real-data validation
* Userdata images from real Android devices (several vendors / kernel versions), with known deleted files.
* Large images (> 64 GB): timing of the node-segment scan (only invalid blocks of node segments are read).
