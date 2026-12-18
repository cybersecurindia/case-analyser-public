# Disk images — contract (v1.1 feature)

Goal: add forensic disk images (E01/Ex01/S01, raw/dd/.001 split, VMDK, VHD/VHDX, QCOW2) as evidence. Read-only,
never mounted by the OS. Everything found flows into the existing pipeline (extraction, containers, entities,
findings, reports) through virtual paths.

## Layers and ownership
| Layer | Package | Owner |
|---|---|---|
| Image / volume / file-system access | `analyser/image/**` | image-engine agent |
| Ingest integration, profiles, verification job, API | `analyser/ingest/image_ingest.py`, `analyser/features/images.py`, `analyser/core/schema_image.sql` | image-ingest agent |
| Windows artifacts (work for files from images AND folders) | `analyser/extract/parsers/windows/**` | windows-artifacts agent |
| UI (Processor "Add disk image", Examiner file-system view) | `web/src/features/images/**` (+ minimal route/menu edits) | image-UI agent |

Libraries: libyal Python bindings (LGPL-3, used as libraries; Windows wheels must be verified for py3.12/3.13):
libewf-python, libsmraw-python, libvmdk-python, libvhdi-python, libqcow-python, libvsgpt-python (GPT),
libvsmbr-python (MBR), libvshadow-python (VSS), libbde-python (BitLocker), libluksde-python, libfsntfs-python,
libfsfat-python, libfsext-python, libfshfs-python, libfsapfs-python. Optional dfVFS (Apache-2.0) only if it
simplifies without pulling GPL code. pytsk3/TSK: NOT used unless its licence is cleared by the lead.

## `analyser.image` Python interface (image-engine agent implements; others code against it)
```python
from analyser.image import open_image, ImageError
img = open_image(path_or_first_segment: str, *, passwords: list[str] = (), bitlocker_keys: list[str] = ())
img.format            # 'ewf' | 'raw' | 'vmdk' | 'vhdi' | 'qcow'
img.size              # media size in bytes
img.segments          # list of segment file paths
img.acquisition()     # dict: stored md5/sha1/sha256 (if any), case_number, evidence_number, examiner, notes,
                      #   acquisition_date, system_date, acquiry software/version, os, media type, sector size,
                      #   error ranges (EWF read errors) — whatever the format records; {} for raw
img.read(offset, size) -> bytes                     # random access (thread/process-safe per handle)
img.hash_stream(algos=('md5','sha1','sha256'), progress=cb) -> dict   # full media hash (for verification)
img.volumes() -> list[Volume]                       # partitions (MBR/GPT/none), VSS stores as extra volumes
Volume: id ('p1', 'p2', 'vss3' …), offset, size, scheme ('mbr'|'gpt'|'none'|'vss'), type/guid, label,
        encrypted: 'bitlocker'|'luks'|None, unlocked: bool, fs_type: 'ntfs'|'fat'|'exfat'|'ext'|'hfs'|'apfs'|None,
        open_fs() -> FileSystem | None
FileSystem.walk(include_deleted=True) -> Iterator[FileEntry]   # streaming, depth-first, never loads all in RAM
FileEntry: path ('/Users/Ravi/x.docx'), name, is_dir, size, allocated: bool, deleted: bool,
           times: {created, modified, accessed, changed, fn_created, fn_modified, fn_accessed, fn_changed}  (epoch UTC floats; None if absent),
           ids: {mft_entry, mft_sequence, inode, parent_ref}, attributes (int/flags list), owner_sid?,
           streams: list[str] (named ADS), resident: bool,
           open(stream: str | None = None) -> BinaryIO   # read-only, seekable; raises for unrecoverable data
FileSystem.unallocated_ranges() -> Iterator[(offset, length)]   # for later carving
```
Picklable "locator" so worker processes can reopen an entry: `entry.locator` (dict: image path, volume id,
fs ids/path, stream) and `open_locator(locator) -> BinaryIO`.

## Evidence model
* `evidence_image(evidence_id PK, image_path, segments JSON, format, media_size, acquisition JSON,
  verify_status: 'not_run'|'running'|'match'|'mismatch'|'no_stored_hash'|'error', verify_result JSON,
  profile, volumes JSON)` in `schema_image.sql`.
* `fs_meta(item_id PK, volume_id, fs_type, allocated, deleted, mft_entry, mft_sequence, inode, parent_ref,
  attributes, owner_sid, resident, fn_created, fn_modified, fn_accessed, fn_changed, changed)` (item ctime/mtime/
  atime keep standard-info / inode times; fn_* are $FILE_NAME times).
* Virtual path: `ev{N}:/{volume label}/…` with volume label like `Partition 2 (NTFS)`, `VSS 3 (NTFS 2024-03-01)`;
  ADS as children `…/file.txt:Zone.Identifier`; deleted entries carry `deleted=1` and live in the same tree
  (plus a virtual folder `[Orphaned files]` per volume for deleted entries with no resolvable parent).
* Items from images: `status` as today; meta.support_note for unreadable data runs; hashes computed while streaming.

## Profiles (ingest option `image_profile`)
| Profile | User files | OS/program files | Windows artifacts | Deleted | Carving |
|---|---|---|---|---|---|
| `triage` | index (no OCR, no thumbnails) | list only | yes | list | no |
| `user_first` (default) | full | list only (+ hash if `hash_system_files`) | yes | recover | no |
| `full` | full | full | yes | recover | no |
| `full_carve` | full | full | yes | recover | yes (analyser/image/carve; also on demand: POST /cases/{c}/evidence/{id}/carve) |
"List only" = item row with path/size/times/fs_meta, no content extraction; recorded with
`meta.processing = 'listed_only'` and counted in the exception/reconciliation report. OS/program paths are defined
in one table (`analyser/ingest/system_paths.py`): Windows\\, Program Files*, ProgramData\\ (except known artifact
locations), $Recycle.Bin is NOT system (it is evidence), pagefile/hiberfil (listed only), WinSxS, driver stores,
macOS /System, /Library (except user Library), Linux /usr /lib /bin /sbin /var/lib except logs.
**Artifact allow-list overrides "list only"**: registry hives (SYSTEM, SOFTWARE, SAM, SECURITY, NTUSER.DAT,
UsrClass.dat, Amcache.hve), *.evtx, Prefetch\\*.pf, *.lnk, AutomaticDestinations/CustomDestinations, SRUDB.dat,
$I* recycle files, $UsnJrnl:$J, $LogFile (phase 3), browser/app databases.

## Options
`verify_image` (default **false**): full-media re-hash compared with the stored acquisition hash; runs as a
separate parallel job; report states the result or "not re-verified by this tool". Can be run later.
`passwords` (existing) + `bitlocker_keys` (recovery keys / passwords), `include_vss` (default false),
`store_natives_profile`: 'all' | 'user' (default: user files + artifacts + anything examined) | 'none'
(image remains the source; case not self-contained for listed-only items — recorded).

## API (image-ingest agent)
`POST /api/process/image-probe {path}` → format, size, segments, acquisition, volumes (with fs types, encryption)
(fast, no hashing) · `POST /api/cases/{c}/evidence` accepts `{kind: 'image', path, label, custodian, options}` ·
`POST /api/cases/{c}/evidence/{id}/verify` → job · `GET /api/cases/{c}/evidence/{id}/image` → evidence_image row ·
`GET /api/cases/{c}/items/{id}/fs` → fs_meta + volume info.

## Deleted-data recovery: metadata carving, deleted-file status, signature analysis, Refine (volume-snapshot agent)
* Options: `metadata_carving` (bool; on for profile `full_carve`), `metacarve_options` {scope: unallocated|all,
  indx_slack, journal}, `deleted_status` (default true). Recovered entries go to
  `ev{N}:/{volume}/[Recovered by metadata carving]/<original parent path or [Path unknown]>/name` with
  `meta.metacarved` provenance (structure, volume/media offset, validation, confidence) and a `metacarved` locator.
* Tables (`schema_recovery.sql`): `recovery_status` (deleted-file status per item), `sig_analysis` (signature status
  per item; `items.ext_mismatch` unchanged), `refine_runs`.
* Overwritten deleted entries are listed with metadata only (not hashed / extracted); partially overwritten ones carry
  the byte ranges in `fs_meta.note` / `meta.support_note`.
* API: `POST /api/cases/{c}/refine`, `GET /api/cases/{c}/refine/{steps,runs}`, `GET /api/cases/{c}/recovery/summary`,
  `GET /api/cases/{c}/items/{id}/recovery`; search filters `sig_status`, `deleted_status`, `metacarved`.
* Details and comparison with X-Ways / EnCase / FTK: docs/validation/recovery-parity.md.

## Carving: pictures, video and audio (media carving agent)
* `analyser/image/carve/carvers_media.py`: structure-based carvers for BMP, TIFF, camera raw (CR2/NEF/ARW/DNG,
  CR3), WebP, HEIC/HEIF/AVIF, ICO/CUR, PSD/PSB, JPEG 2000; MP4/MOV/3GP/3G2/M4V, AVI (+ OpenDML), MKV/WebM,
  FLV, WMV/WMA (ASF), MPEG-PS/TS (off by default); WAV/RF64, AIFF, MP3, AAC (ADTS), AMR/AMR-WB, Ogg
  (Opus/Vorbis/FLAC/Speex/Theora), FLAC, M4A. End of file from the structure; validation by sample tables, CRCs,
  frame chains, declared sizes and Pillow decode; partial with the reason otherwise.
* Signatures may give the magic's position in the header (4th tuple element, e.g. `ftyp` at +4); the scanner's
  pre-filters are exact and vectorised in both aligned and unaligned mode.
* Coverage table, throughput and limits: docs/validation/carving-media.md.

## Carving engine: slack, fragments, archives, system records, user signatures (carving-engine agent)
* Presentation (X-Ways style): per volume `[Carved files]/Carved_<sector>[_<byte>].<ext>` and
  `[File slack]/Slack_<sector>_<byte>.<ext>`; `meta.carved` holds offset / sector / media offset, method, validation,
  complete vs partial, source (`unallocated` | `slack` | `volume`), owning file of slack, fragment runs and
  `duplicate_of`. A read-only `[Unallocated clusters]` virtual item per volume (locator kind `unalloc`, status
  `unsupported`, never hashed or stored) opens in the hex viewer.
* Options (`carve_options` / POST …/carve): `scope` unallocated (default) | volume, `skip_allocated` (default on),
  `carve_slack` / `slack_strings` (default on), `fragments` (bifragment JPEG, default on), `i30_slack` (default on),
  `duplicates` mark (default: kept, marked "duplicate of <item>", `is_duplicate` set by finalise) | skip,
  `min_sizes` / `max_sizes` per type, plus the existing `types`, `alignment`, `text`, `keep_invalid`.
* File-system API: `FileSystem.slack_ranges()` (NTFS non-resident runs, FAT/exFAT cluster chains, ext extents),
  `FileSystem.file_data_runs()` (logical data of allocated files, used to skip hits in whole-volume mode).
* Multi-run results: a carver result may carry `runs` [(volume offset, length)…]; hashes, locators
  (`runs`, `media_runs`) and `open_carved` follow the runs exactly.
* `carvers_misc.py`: RAR4/RAR5, 7z, GZIP, BZIP2, XZ, CAB, EVTX files + orphan chunks, registry hives + orphan hive
  bins, LNK, Prefetch (SCCA / MAM), $I records, SQLite WAL, orphan USN records. Carved EVTX chunks, USN runs and
  $I records are parsed by the Windows parsers. `TYPE_INFO {type: {label, group}}` in an extension module feeds
  `GET /api/carve/types` (UI type picker).
* User signatures: `<data_dir>/carving_signatures.json` (global) + `<case>/carving_signatures.json`; API
  `/api/carve/signatures`, `/api/cases/{c}/carve/signatures`, validate / export (CSV, JSON). Digest of the set used is
  in the carving summary (`user_signatures.sha256`).
* NTFS history: `analyser/extract/parsers/windows/ntfs_history.py` — `$LogFile` records → `fs.logfile`, `$I30`
  index slack → `fs.i30_slack` (on the folder item; during carving). USN journal records stay `win.usn`.
* Coverage table, end detection, validation and limits: docs/validation/carving-engine.md.

## APFS snapshots / recovered objects, F2FS, hex templates (filesystems agent)
* **APFS** (`filesystems/apfs.py` + built-in reader `filesystems/apfs_raw.py`, experimental). Live tree via
  libfsapfs (FileVault volumes unlock with a case password; the unlocked libfsapfs handle is now kept, fixing
  "locked again" reads); when libfsapfs is missing or fails, the built-in reader lists unencrypted volumes.
  `walk(include_deleted=True)` adds: every snapshot as `/[APFS snapshots]/<name> (xid N)/…` (that snapshot's own
  tree and content) and `/[Recovered APFS objects]/xid <N>/<original path>` — inodes found in older checkpoints'
  trees (copy-on-write diff against the current tree) or in stale file-system leaf nodes in free space (bounded scan,
  `CASE_ANALYSER_APFS_RECOVERY_SCAN_MB`, default 256) that are no longer in the current tree. Unallocated space from
  the space-manager bitmaps (reported once per container, on its first volume); file slack from extents (not on
  FileVault volumes). Limits and method: docs/validation/apfs-extended.md.
* **F2FS** (`filesystems/f2fs.py`, pure Python, read-only, experimental): Android `userdata` / raw F2FS images are
  detected (magic `0xF2F52010` at byte 1024) and listed — checkpoint + NAT/SIT journals, inline data/dentries,
  direct/indirect addressing; deleted entries best effort (stale inode blocks in node segments, cleared dentry
  slots validated with the f2fs dentry hash); unallocated space from the SIT valid maps; file slack. File-based
  encryption (FBE) is not decrypted (hex names, ciphertext content). docs/validation/f2fs.md.
* **Hex templates** (`core/hextemplates.py`, `features/hextemplates.py`, UI: Hex tab → Templates): X-Ways-style
  data-structure templates defined as JSON (`analyser/data/hex_templates/*.json`; user templates in
  `<data_dir>/hex_templates/`). docs/validation/hextemplates.md.

## Carving: documents, mail and Tally data (documents carving agent)
* `analyser/image/carve/carvers_docs.py`: RTF, HTML, XML (XHTML, SVG, plist, KML/GPX, Office 2003 XML, flat ODF,
  FB2), PostScript/EPS (incl. DOS-EPS), WordPerfect (always partial: no length in the format), MS Write, OneNote,
  DjVu, CHM, Lotus 1-2-3, vCard, iCalendar; PST/OST (ANSI, Unicode, 4k-page: `ROOT.ibFileEof`, header + page CRCs),
  Outlook Express DBX, mbox runs, Apple EMLX; Tally XML exports; dBase/FoxPro tables.
* `ALIGNED_SIGNATURES` (emlx, dbf): weak magics searched only at sector starts (`carvers.ALIGNED_SIGNATURES`,
  `scanner._signatures`).
* Tally: `analyser/extract/parsers/tally.py` turns Tally XML exports into `finance.voucher` / `finance.ledger`
  artifacts (category Financial); binary company data / backups are recognised by name only (format not public).
* Coverage table, end detection, validation, limits and core recommendations: docs/validation/carving-documents.md.
