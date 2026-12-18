# Volume systems: md RAID, LVM2, Windows dynamic disks, Storage Spaces, hardware RAID, VeraCrypt — validation notes

Modules (all read-only, pure Python except where noted):

| Module | What |
|---|---|
| `analyser/image/mdraid.py` | Linux md (mdadm) superblocks 0.90 / 1.0 / 1.1 / 1.2, array assembly |
| `analyser/image/lvm.py` | LVM2 PV label, metadata area, text metadata → VGs / LVs |
| `analyser/image/ldm.py` | Windows dynamic disks (LDM database: PRIVHEAD / VMDB / VBLK) |
| `analyser/image/storagespaces.py` | Windows Storage Spaces pool-member **detection** |
| `analyser/image/veracrypt.py` | VeraCrypt / TrueCrypt detection heuristic and decryption with a password |
| `analyser/image/raidmap.py` | RAID-0/1/4/5/6/10/linear mapping (also degraded), hardware-RAID parameter ranking |
| `analyser/image/arrays.py` | multi-image "array evidence" (`*.caarray` descriptor opened like an image) |
| `analyser/image/volsys.py` | hooks into volume discovery (`volumes.py`: `_volsys_disk`, `_volsys_expand`) |
| `analyser/features/volume_arrays.py` + `web/src/features/volarrays/` | Process › RAID / multi-disk… tool |

Tests: `tests/test_volume_systems.py` (builders in `tests/volsys_builders.py`).

## How it appears to the examiner
* Volumes of these systems are listed like partitions, with stable ids derived from their parent (`p2.lv1`,
  `p1.md1`, `p1.dyn3`) so file locators keep working, and names that say what they are:
  `LVM vg0-root (ext)`, `md srv:0 RAID-1 degraded (ext)`, `Dynamic Volume2 spanned (NTFS)`. These names are the
  first folder of every item's virtual path (`ev3:/LVM vg0-root (ext)/home/...`).
* The container itself is labelled (`Partition 2 (LVM physical volume)`, `… (md RAID member, RAID-5)`,
  `… (Windows dynamic disk (LDM))`, `… (Storage Spaces pool member)`, `… (possibly encrypted)`). A logical volume
  that cannot be reconstructed is still listed, `(not reconstructed)`, with the reason in `error`
  (e.g. "LV extents lie on physical volume(s) not present in this evidence: pv1 (PV UUID …, last seen as /dev/sdb1)
  – add the other disk image(s) as one array evidence").
* **Several images = one evidence**: Process › *RAID / multi-disk…* (current case). The examiner lists the member
  images; *Find metadata* groups them by md array UUID, LVM volume-group UUID or LDM disk group and says what is
  missing. *Create array evidence* writes `<case>/arrays/<name>.caarray` (audited `array.descriptor.create`) and
  shows how it opens; the file is then added as a disk image (Add evidence; the path is recognised as an image). For
  hardware RAID the examiner enters level / stripe size / parity rotation / start offset / member order (one line per
  member, `-` for a missing one) or lets *Test parameters* rank candidates.
* Reader edition: all of this is processing and is refused (`/process/*`, `/cases/{c}/process/*` are in
  `READER_BLOCKED`). Opening an existing array evidence for review works in both editions.

## Method and what was checked
### Linux md RAID
* Superblock locations: 1.2 at 4 KiB, 1.1 at 0, 1.0 at `((sectors − 16) & ~7)`, 0.90 at the last 64 KiB-aligned
  64 KiB. Fields per the md on-disk layout (kernel `md_p.h`, used as format documentation only). Member role comes
  from `dev_roles[dev_number]` (1.x) / `this_disk.raid_disk` (0.90) — member images may be given in any order.
  Checksums are computed and reported (`checksum_ok`), not required. When two members claim one role, or a member's
  event counter is behind, the newer one wins and the stale one is reported (`stale_members`).
* RAID-5 layouts: left/right × symmetric/asymmetric, parity-first, parity-last (RAID-4) — formulas checked against
  the kernel's `raid5_compute_sector`. RAID-6: left-symmetric, one missing member (data or P). RAID-10: near copies.
* Synthetic members are written by an independent writer (`raid_split` + superblock writer) and **cross-checked with
  `mdadm --examine`** (mdadm 4.3 reports level, layout, chunk, role and "Checksum : … correct" for our 1.2 and 0.90
  superblocks). The md kernel driver is not available in the sandbox, so mdadm could not assemble arrays itself.
* Tested: RAID-0 (3), RAID-1 (2), RAID-5 (3, 4; all four layouts), RAID-10 near-2 (4); RAID-5 with each of the
  three members missing; 0.90 degraded; RAID-1 member partition inside a single disk image; "too many missing"
  refused; a RAID-5 member alone explains what to do. Content and FAT file contents match byte for byte.

### LVM2
* Label (`LABELONE` in sector 0–3, CRC checked), PV header (UUID, data/metadata area lists), metadata area header
  (`" LVM2 x[5A%r0N*>"`), raw locations (circular buffer incl. wrap, CRC checked), text metadata parser. The newest
  metadata (`seqno`) across the PVs of a VG wins. PE location = `pe_start + pe × extent_size`.
* Segment types: `striped` (linear and N stripes), `mirror` / `raid1` (first complete image), `zero`. Thin pools /
  thin LVs, snapshots (COW), cache, VDO, raid4/5/6/10 LVs are **listed as not reconstructed** with the reason.
* Real-data checks: (1) dfVFS `lvm.raw` (LVM2 tools output, Apache-2.0 fixture) — VG / LV names, sizes and the
  first 64 KiB of each LV are identical to **libvslvm** (pyvslvm 20260901, LGPL, test-only cross-check);
  (2) during development, metadata written by **lvm2 2.03.16** (`vgcreate -s 1M`, `lvcreate`, `lvextend` creating a
  two-segment LV) parsed to exactly the PE ranges `lvs -o seg_pe_ranges` reports (`lvA 0-3,7-8; lvB 4-6`).
  (Device-mapper is not available in the sandbox, so LVs could not be activated with the real tools.)
* Synthetic: multi-segment LV whose second segment lies before the first on the PV, 2-PV striped LV (single image:
  reported missing PV with its UUID and device; two images as one array: readable), thin pool reported.

### Windows dynamic disks (LDM)
* PRIVHEAD at sector 6 (MBR disks) / last sector of the "LDM metadata" GPT partition; VMDB at config start + 17;
  VBLK records incl. multi-part records; DSK3/DSK4, CMP3, PRT3, VOL5 field layout as documented by the Linux
  kernel LDM parser (format documentation only). Volumes: simple, spanned (ordered by volume offset), striped (column
  index, chunk size), mirrored (two components; first complete used), RAID-5 (**left-asymmetric parity assumed**,
  recorded as `raid5_layout_assumed`). The 0x42 partition is always expanded even when the first dynamic volume's
  file system is visible at its start (`fs_at_partition_start`).
* **Synthetic only, MBR dynamic disks only** (the GPT variant is implemented but untested; the writer in the tests
  follows the same documented layout): a 3-disk group with all five layouts;
  single disk (simple + mirror readable, others explained), 3 disks as one array (all readable), 2 of 3 disks
  (RAID-5 rebuilt from parity, stripe refused).

### Storage Spaces
* Detection only: GPT type `e75caf8f-f680-4cee-afa3-b001e56efc2d` and/or `SPACEDB` header; reports header offset,
  SDBC/SDBB record counts, candidate GUIDs and UTF-16 strings. **Virtual disks (spaces) are not reconstructed**: the
  slab mapping is not publicly documented and we do not guess it. The volume's `error` tells the examiner to image the
  mounted space on the live system or use a specialised tool.

### Hardware RAID (examiner parameters)
* `RaidSource` with member order, stripe size, level (0/1/5/6/10/JBOD), parity rotation, start offset; missing
  members for RAID-1/5/10. *Test parameters* enumerates orders × stripe sizes × rotations × offsets (fixed order,
  capped at 5000; deterministic) and scores each reconstruction: MBR/GPT validity, then per file system NTFS boot
  sector + MFT records carrying their own record number + `$MFTMirr` = `$MFT` + backup boot sector; ext superblock
  + backup superblocks in later groups; FAT boot sector + identical FAT copies. The result reports ties
  (`unique: false`) honestly.
* Synthetic test: a 3-disk RAID-5 (64 KiB, left-symmetric) given in shuffled order is ranked uniquely first and
  reproduces the original disk byte for byte; degraded (one member missing) ranks the correct order first.
  Limitation found while testing: checks that sit only at power-of-two aligned offsets cannot distinguish stripe
  sizes (they land on the same member offset for every stripe size) — the score then ties and the UI says so.

### VeraCrypt / TrueCrypt
* **Detection** (no password): no known structure + size multiple of 512, ≥ 292 KiB + entropy ≥ 7.99 bits/byte in
  four 64 KiB samples (the first starts at 4 KiB so a wiped primary header does not hide a container). Reported as
  *possibly encrypted* with the measured entropies. This cannot be proven without the password; wiped/random areas
  look the same. MBR system encryption is suggested when sector 0 contains the VeraCrypt/TrueCrypt boot loader.
* **Decryption**: header = salt (64) + 448 bytes XTS-decrypted with the header key (data unit 0); success needs
  magic `VERA`/`TRUE` and both CRC-32s. Tried: normal header (0), hidden header (64 KiB), backup headers (end − 128 KiB /
  − 64 KiB) when the primary is blank; MBR system encryption header at sector 62 (whole-drive view: the encrypted
  range is decrypted, the rest passes through — partially encrypted drives work). Data units are 512-byte sectors
  numbered from the host start (volume) / drive start (system).
* KDFs: PBKDF2-HMAC-SHA-512 / SHA-256 / BLAKE2s-256 / RIPEMD-160 (VeraCrypt iterations incl. PIM formulas, and the
  TrueCrypt legacy counts), Argon2id (VeraCrypt 1.26.x parameters, `cryptography`). Ciphers: AES-256-XTS
  (`cryptography`), Camellia-256-XTS (XTS built on `cryptography`'s Camellia block cipher).
  **Not supported (reported in the volume info): Whirlpool and Streebog KDFs; Serpent, Twofish, Kuznyechik and all
  cascades** — no permissively licensed, vetted implementation is available in the dependencies.
* Passwords come from the case password list (the same list used for BitLocker / LUKS). Syntax for PIM and keyfiles:
  `secret|pim=485`, `secret|keyfiles=D:\keys\a.jpg,D:\keys\b.bin|pim=10`. Keyfile pool: VeraCrypt CRC-32 mixing
  (first 1 MiB per file, 64- or 128-byte pool).
* BitLocker recovery keys / .BEK paths in the case key list are not tried as VeraCrypt passwords.
* Cost: every password is tried with every KDF (deliberately slow: ~10 s per header location per password on one
  core; KDFs run in parallel threads). Results, including failures, are cached per process by header bytes, so worker
  processes and re-discovery do not repeat it. `veracrypt.ENABLED_PRFS` can narrow the KDF list.
* Checks: synthetic volumes (independent writer in `tests/volsys_builders.py` using `cryptography` AES-XTS) are
  **accepted by `cryptsetup tcryptDump --veracrypt`** (cryptsetup 2.7, test-time cross-check: version 5, sector size
  512, data offset 131072, `sha512`, `aes`, `xts-plain64`) for a plain password + PIM and for password + keyfile + PIM,
  and the hidden-volume header (`--tcrypt-hidden`). Camellia could not be cross-checked (no kernel crypto API in the
  sandbox). Decrypted FAT contents match. System encryption (full and partial), hidden volume, damaged primary header
  (backup used), wrong password, random partition, zero partition: tested.

## Integration
* Ingest: nothing changed in the ingest code — the new volumes come out of `Image.volumes()` like partitions, so
  profiles, volume selection, locators (worker processes), resume and hashing work unchanged. Verified by an
  end-to-end ingest of an LVM disk (items under `ev1:/LVM vg0-root (FAT)/…`).
* Array evidence (`.caarray`): `detect_format` recognises the descriptor; `Image` delegates to `ArrayBackend`.
  `acquisition()` lists every member with its own stored hashes; the media of an md / hardware-RAID array is the
  reconstructed array (its hash is of the reconstruction, not of any member) — **verify each member image
  separately**. For LVM / LDM arrays the media is the members concatenated and the volumes are the LVs / dynamic
  volumes.

## Limits — say so in reports
* LDM and Storage Spaces have **no real-data validation yet**; LDM RAID-5 parity rotation is assumed (left-asymmetric).
* md: RAID-10 far/offset layouts, RAID-6 with two missing members, arrays caught mid-reshape, RAID-0 with members of
  different sizes beyond the first zone, external-metadata (IMSM/DDF) containers: not reconstructed (reported).
* LVM: thin, snapshot, cache, VDO, raid4/5/6/10 LV types not reconstructed; only the newest metadata is used (older
  metadata generations in the circular buffer are not offered as history).
* VeraCrypt: unsupported KDFs/ciphers above; GPT/EFI system encryption (DcsBoot) is not handled (MBR only);
  VeraCrypt **file containers** inside a file system are not yet opened automatically (they are files; the
  detection heuristic applies to partitions / whole disks).
* Hardware RAID ranking is a heuristic aid; vendor metadata (Intel RST, LSI DDF, Adaptec) is not parsed.

## What needs real-data validation
1. LDM: disks from Windows 10/11 (MBR and GPT dynamic disks) with simple, spanned, striped, mirrored and RAID-5
   volumes (compare file hashes with the live system).
2. md: arrays created by mdadm on real disks (1.2 and 0.90; RAID-5 all layouts, RAID-6, RAID-10 near-2), images of
   each member; one member removed.
3. LVM: a distribution install (LUKS → LVM, LVM → ext4 / xfs) and a two-disk VG.
4. VeraCrypt: containers and partitions created by VeraCrypt 1.26 (SHA-512, SHA-256, BLAKE2s, Argon2id; AES,
   Camellia), with PIM and keyfiles; MBR system encryption of a Windows install; TrueCrypt 7.1a volumes.
5. Hardware RAID: images of disks from a PERC / Smart Array controller with known parameters.
6. Storage Spaces: pool disks from Windows Server — at least to confirm detection and the reported header fields.

## Reproducibility
Parameters and decisions are recorded in each volume's `info` (stored in `evidence_image.volumes`): md metadata
version / level / layout / chunk / roles present & missing / stale members; LVM VG/LV UUIDs, seqno, segment types,
metadata CRC; LDM disk group, layout, assumed RAID-5 rotation; VeraCrypt format, KDF, iterations, cipher, header
location; array descriptors keep the member list, parameters, creator and time.
