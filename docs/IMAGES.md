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
