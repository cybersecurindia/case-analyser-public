# Forensic imaging (acquisition) - validation notes

Case Processor > **Acquire image…** (start screen and sidebar). The free Case Examiner (reader edition) cannot
acquire: every `/api/acquire/*` endpoint answers 403 (`analyser/edition.py` `READER_BLOCKED` plus a check in the
endpoints, GET included).

Code: `analyser/acquire/` (engine, E01 writer, sources, drive listing, logical ZIP, log),
`analyser/features/acquire.py` (API, jobs), `web/src/features/acquire/` (wizard). Tests: `tests/test_acquire.py`,
`tests/ui/acquire.spec.js`.

## What it does

| Source | How it is opened (read-only) | Output |
|---|---|---|
| Physical disk - Windows `\\.\PhysicalDriveN`, Linux `/dev/sdX`, `/dev/nvme0n1`, macOS `/dev/diskN` | Windows `CreateFileW(GENERIC_READ, share read+write)`; POSIX `os.open(O_RDONLY)` (macOS through `/dev/rdiskN`) | E01 or raw |
| Logical volume - `\\.\C:`, `/dev/sdb1` | same | E01 or raw |
| Existing image (E01/Ex01/S01, raw/split, VMDK, VHD/X, QCOW) | image engine (`analyser.image.open_image`, read-only) | E01 or raw (conversion) |
| File treated as a device | `os.open(O_RDONLY)` | E01 or raw |
| Files and folders (logical) | `os.open(O_RDONLY)` per file, links not followed | ZIP + manifest |

* **E01**: EWF version 1, EnCase 6 layout (header2 x2, header, volume, sectors/table/table2 groups, data, error2,
  digest, hash, done), zlib level 0-9, 64 sectors per chunk by default, segment files `.E01 … .E99, .EAA …`
  with a configurable segment size (soft limit: a segment may exceed it by a few KiB of trailing metadata). Case
  number, evidence number, examiner, description, notes, drive model and serial are written to the header
  (UTF-16 `header2` + ASCII `header`; tabs/new lines in the values become spaces). MD5 is stored in the `hash`
  section, MD5 + SHA-1 in the `digest` section. **Ex01 is not written** (EWF2 is a different format; no writer).
* **Raw (dd)**: `name.001`, `.002` … (segment size 0 = a single `name.001`).
* **Logical ZIP** (instead of AD1 / L01 - see "Choices"): `name.zip` (ZIP64), members under the selected item's
  name with the folder structure, empty folders included; stored uncompressed by default (deflate optional);
  NTFS extra field (0x000A) with modified / accessed / created times at 100 ns; `_acquisition/manifest.csv` and
  `_acquisition/acquisition.json` inside, `name.zip.manifest.csv` next to it (path, type, size, MD5, SHA-1,
  SHA-256, times in UTC with ns, mode, attributes, link target, status, error).
* **Hashes**: MD5, SHA-1 and SHA-256 are computed while reading ("acquisition hashes", over the data written
  to the image, zero-filled sectors included). SHA-256 has no place in EWF1; it is in the log and the record.
* **Bad sectors** (like FTK Imager / ewfacquire): a failed 1 MiB block read is retried N times (default 2), then
  read sector by sector, each sector retried N times; sectors that still fail are zero-filled, merged into ranges,
  written to the E01 `error2` section and listed in the log.
* **Verification** (default on): the finished image is re-opened - E01 with **libewf (pyewf)**, an independent
  implementation, raw with the image engine - every byte is re-read and MD5/SHA-1/SHA-256 compared with the
  acquisition hashes; for E01 the hashes stored inside the image and the media size are compared too. Logical ZIP:
  every member is re-hashed against the manifest and the ZIP file is re-hashed. Result `verified` or
  `verification_failed` (shown in red; the image is not added to a case).
* **Acquisition log** next to the image, never overwritten: `name.E01.txt` (UTF-8, CRLF; FTK-Imager-like:
  tool + version + OS, case information, source details incl. model / serial / bus / removable / partitions,
  sector size and count, image settings, segment list with sizes, computed hashes, start / finish / duration,
  verification results, bad-sector ranges, warnings, hash definitions), `name.E01.pdf` (same text) and
  `name.E01.json` (machine-readable record). Cancelled / failed runs write
  `name.acquisition-cancelled.txt` / `-failed.txt`.
* **Audit**: every run is appended to `<workspace>/acquisitions/register.jsonl` (hash-chained: each entry carries
  the SHA-256 of the previous one) with actor, source, destination, status, hashes, verification result and the
  SHA-256 of the log files. When a case is chosen, `acquire.start` and `acquire.<status>` rows are written to the
  case audit trail (hash-chained by the case), and optionally the verified image is added to the case as evidence
  through the normal evidence endpoint (E01/raw as a disk image, ZIP as a file).
* **Safety checks** before start (`POST /api/acquire/check`): elevated privileges for disks/volumes (Windows:
  Administrator - the app explains how to restart elevated and never elevates itself; Linux/macOS: root or
  read access to the device), the source is the running system disk / a read-write mounted volume (warning that
  needs explicit acknowledgement), destination on the disk being imaged (refused), existing output files
  (refused - nothing is ever overwritten; output files are opened with mode `x`), free space, FAT32 4 GiB limit,
  write-blocker reminder.
* Cancel: stops within one block; the incomplete image files this run created are deleted (only files opened
  by this run with mode `x`), the log records the cancellation.

## Choices

* **Own E01 writer**: the bundled libewf-python wheel is built without zlib and refuses write access
  (`libewf_handle_open: write access currently not supported - compiled without zlib`), and GPL code is not allowed.
  The writer follows the public libewf format documentation and the section layout `ewfacquire -f encase6`
  produces; each image is then verified by libewf itself.
* **Logical container = ZIP**: AD1 is proprietary and undocumented. L01 cannot be written by libewf, and its
  file-entry sections (`ltree`, `ltypes`) are only partly documented, so an own L01 writer could not be validated
  against EnCase; a wrong L01 would be worse than an honest, openly specified container. ZIP (PKWARE APPNOTE,
  ZIP64) is readable by every forensic suite and by this tool's ingest; the manifest carries the hashes and exact
  timestamps that ZIP itself cannot hold.
* **E01 of a source whose size is not a whole number of sectors** (only possible for "file as device"): EWF
  stores whole sectors, so the last sector is zero-padded; both the padded-media hashes and the source-only hashes
  are recorded with a warning. Raw images are never padded.

## Tests (`tests/test_acquire.py`, synthetic data only)

* E01 round trip of a generated disk (MBR + random + text + zeros), split in 1 MB segments: libewf reads every
  byte back, stored MD5/SHA-1 equal the computed ones, header values (incl. Devanagari examiner name) are read by
  libewf, the image engine opens it and reports the metadata; source bytes and mtime unchanged; the source file
  descriptor is `O_RDONLY`.
* `ewfverify` (libewf-tools) accepts images at compression 0, 1, 9 and `ewfinfo` shows the case metadata (when
  installed).
* 4096-byte sectors; odd-sized source padding.
* Reader shim with injected read errors: permanent bad sectors are zero-filled, transient ones recovered by the
  retries, ranges merged, `error2` parsed by `analyser/image/ewf_sections.py`, log content; with 0 retries the
  transient sectors are lost and counted.
* Raw split sizes and contents; raw -> E01 -> raw conversion through the image engine keeps every byte.
* Verification detects a changed byte in a raw image, a corrupted chunk in an uncompressed E01, and wrong
  expected hashes.
* Refuses to overwrite; cancel removes partial files and logs the cancellation.
* TXT/PDF/JSON log content.
* Logical ZIP: structure, empty folder, Unicode names, symlink recorded not followed, exact mtime in the NTFS
  extra field and manifest, member hashes, tampering detected, destination-inside-source refused.
* A real block device: a read-only loop device backed by a synthetic file (runs only as root with `losetup`).
* API: drive listing, check, warning acknowledgement (409 until acknowledged), start, progress, verified result,
  image added to a case as evidence, case audit rows, workspace register chain, logical through the API, 403 in the
  reader edition (GET and POST).

Throughput measured in the shared 4-core development VM (256 MiB, half random): E01 level 6 ~70 MB/s, raw
~250 MB/s, plus the verification pass. Real disks are usually limited by the device / USB bridge.

## Not verified here - needs real-data validation before court use

* **Windows physical drives and volumes**: drive listing (IOCTL_STORAGE_QUERY_PROPERTY, drive layout, volume disk
  extents), opening `\\.\PhysicalDriveN` / `\\.\C:` read-only, sector-aligned reads, size via
  IOCTL_DISK_GET_LENGTH_INFO and the Administrator detection were written to the Win32 documentation but could
  not be run in the Linux development environment. Test on Windows 10/11 with a USB stick behind a hardware
  write-blocker and compare hashes with FTK Imager.
* **macOS** (`diskutil` listing, `/dev/rdiskN` reads): untested.
* Open the produced E01 in **EnCase, FTK Imager, X-Ways and Autopsy** and compare the hashes and the header
  fields; only libewf (pyewf, ewfverify, ewfinfo 20140814) has been used here.
* Behaviour with a physically failing disk (timeouts, USB resets, very slow sectors): simulated with a reader shim
  only. Very large error areas are read sector by sector with retries and can be slow, as in other imagers.
* Disks > 2 TiB / 4Kn native disks / NVMe: logic is size-independent (64-bit offsets, sector size from the
  device), but not exercised with real hardware.
* No resume of an interrupted acquisition (not required); a server restart during an acquisition loses the job
  status - the partial files are left on disk without a log in that case.
