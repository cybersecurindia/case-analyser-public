# Targeted processing ("Remote access & file transfers" first)

The examiner adds a disk image, folder or mobile extraction and ticks one module instead of running the whole
pipeline (comparable to AXIOM's artifact selection or KAPE targets). Code: `analyser/ingest/targeted.py`, module
registry `analyser/ingest/targeted_modules/`, API `analyser/features/targeted.py`, UI `web/src/features/targeted/`.
Tests: `tests/test_targeted_processing.py`, `tests/test_quick_triage.py` (quick triage against the full listing),
`tests/ui/targeted.spec.js`.

## What it does

Ingest option `targeted_modules: ["remote_access"]` (absent or `null` means full processing).

| Evidence | Metadata | Content read, hashed and analysed |
|---|---|---|
| Disk image (all volumes, deleted and orphaned entries, ADS, VSS when included) | every entry (name, path, size, MACB, MFT/inode ids, deleted flag) | only entries matching the module's path patterns, deleted ones included |
| Folder | every file | matching files, plus top-level evidence containers (UFDR, CLBX, ZIP, TAR, ADB `.ab`, Oxygen, iTunes `Manifest.plist`/`Manifest.db`, Huawei `info.xml` …) |
| Mobile extraction (single file) | every member | the container is hashed and expanded. Every extracted member is hashed and stored, but only matching members are analysed (matched on logical path) |

Files that were not selected get `meta.processing = "listed_only"`, `listed_reason = "targeted processing: not
selected"`, and either `content_hashed = false` (loose and disk-image files: not read) or `content_hashed = true`
(container members: already extracted, so they are hashed and stored). Their names stay searchable, but their content
is not indexed.

Finalise runs only the steps the modules declare (`remote_access`, `windows_artifacts`, `os_artifacts`,
`app_finder`) plus these mandatory steps: `hashsets`, `recovery`, `timezones`, `automation`, `artifact_tags`,
`os_artifacts`. Dedup, keyword lists and the manifest always run. OCR, thumbnails, entity extraction,
speech-to-text, translation, two-phase deep processing and file or metadata carving are switched off unless a module
declares that it `needs` them.

### Quick triage listing (disk images, default for "Analyse remote access only")
Ingest option `targeted_listing`: `"quick"` (default for the remote access module) or `"full"`.
- **quick:** the NTFS volume's file table is listed once (the sequential `$MFT` reader of
  `analyser/image/filesystems/ntfs_mft.py`, which is the default NTFS walk; `CA_NTFS_WALK=libfsntfs` or any `$MFT`
  parse error falls back to the libfsntfs walk). Every entry (allocated, deleted, orphaned) is written to the compact
  table `fs_index` (`analyser/core/schema_fs_index.sql`: evidence, volume, path, lower-case name, size, folder and
  deleted flags, MACB times, `$FILE_NAME` created time, MFT entry / sequence, parent entry) by bulk inserts: no case
  item, no full-text row, no per-file decision. Only entries that match the module's path patterns (deleted ones
  included, and files with a matching alternate data stream) become case items, created exactly as in the full
  listing (same vpaths, `fs_meta`, hashing and analysis), together with their folder chain. Those folders get their
  times and MFT ids from the listing. `fs_index.item_id` links the entries that became items.
- **full:** today's behaviour: every entry is a case item (`listed_only` for non-matching files).
- Non-NTFS volumes (FAT, exFAT, ext, APFS, HFS+ …) always use the full listing.
- **Metadata only:** `fs_index` is a DERIVED table (`analyser/ingest/reingest.py` `DERIVED_REFS`). Its entries
  cannot be searched, tagged or exported, and their content is never read. The remote-access correlation
  (`features/remote_access.py::_items_by_name`) uses it as a fallback for transferred files that are not case items
  (same rules: full path, name and size, name in folder, name only, created time, USN MFT reference). Such matches
  have no item id and are marked **"file-system listing only (content not examined)"** in the match detail and the
  transfer verdict, so a quick triage gives the same found / found-deleted / not-found verdicts as the full listing.
- **Progress:** while `$MFT` pass 1 runs, before any entry is yielded, the line reads "Reading file table
  (MFT)… N of M records". This uses the walk hook `ImageIngestor.walk_progress_hook`, set in both listing modes. It
  also checks for cancel, and a cancel never falls back to the libfsntfs walk. After that the line reads "Reading
  file table (MFT)… N entries (rate/s); M matching files". The scan log line records the
  entries, the time, the rate and the walk actually used (`mft` or the libfsntfs fallback). The volume record in
  `evidence_image.volumes` keeps `quick_listing` (entries, items, deleted, seconds, source).
- **Recorded:** the `ingest.targeted` audit entry has `listing` and `listing_text`. `options.targeted_result` has
  `listing`, `index_only` (files only in the listing) and `listed_items`. The scope text becomes "Targeted: Remote
  access (quick triage)". The processing report and the exhibit details state the listing mode. The Remote access
  annex header says how many files are in the listing only and that matches against it are marked. The
  exception-report notes count listing-only files as not selected. The reconciliation balances, because it compares
  case items, and listing-only entries are not items.
- **Process fully after quick triage:** the image is walked again with resume semantics. Existing items (the
  matches and their folders) are re-used by vpath and MFT entry, with the same ids, tags and findings. Every other
  entry becomes an item with the evidence's image profile, and the evidence's `fs_index` rows are then removed. The
  result is the same item tree as "full listing, then Process fully" (tested).
- **UI:** with "Analyse remote access only" (Sources step) or Targeted (Options step), the checkbox **"Full file
  listing (slower)"** switches to the full listing. Quick triage is the default.

### Remote access module (v1.0.0)
The module combines about 210 of its own patterns with every `PATH_PATTERNS` list declared by the parser modules,
imported at start-up: `parsers/remote/*` (RA-WIN) and `parsers/mobile/android|ios/remote_apps.py` (RA-MOB). If a
parser module is missing, that ImportError is ignored. The API and the audit report the total, about 490 patterns
today. The patterns cover:
- **Remote tools:** AnyDesk, TeamViewer, UltraViewer, RustDesk, HopToDesk, AirDroid, Splashtop, ScreenConnect,
  AnyViewer, Ammyy, AeroAdmin, Supremo, Radmin, VNC variants, Chrome Remote Desktop, Zoho Assist, LogMeIn, RemotePC,
  Quick Assist, MeshCentral and RDP (`*.rdp`, bitmap cache). The logs, configuration and installation folders are
  covered on Windows, macOS and Linux. Distinctive log names (`ad.trace`, `connection_trace.txt`,
  `Connections_incoming.txt`, `TeamViewer*_Logfile*.log` …) match in any location.
- **Correlation sources:** registry hives with their transaction logs, Amcache, and the EVTX logs listed in the
  contract (Security, System, Application, TerminalServices, RemoteDesktopServices, WinRM, PowerShell, TaskScheduler,
  Firewall …). Also `$UsnJrnl:$J`, `$LogFile`, Prefetch, LNK and Jump Lists, SRUM, PowerShell history, scheduled
  tasks, startup folders and the hosts file. `$MFT` content is not parsed separately, because the walk already
  records every entry's MFT metadata.
- **Phones:** the remote apps' data folders (internal, `user_de`, external `Android/data`, AirDroid/AnyDesk download
  folders, ADB/Huawei `apps/…`, iOS `AppDomain-…`). Also `packages.xml`, usage stats, SMS/MMS, call logs,
  KnowledgeC, `applicationState.db`, and the UPI/bank app databases used for the fraud-indicator leads.

Matching is case-insensitive. Globs match at any path-segment boundary: `**` matches any depth and `*` matches
within one segment. Parser globs written with fnmatch semantics (`*/x/*`) are widened to `**/x/**`. Patterns are
platform-aware: NTFS uses Windows patterns, APFS/HFS+ use macOS and iOS, ext uses Linux and Android, and FAT, exFAT
and containers use all of them. A segment index tests each path against only the few candidate patterns, about 2 µs
per path.

### Adding a module
Create `analyser/ingest/targeted_modules/<id>.py` with `MODULE = TargetModule(...)`, then append the id to `KNOWN`.
The wizard lists modules from `GET /api/process/targeted-modules`.

## Recording (court-readiness)
- **Audit:** `ingest.targeted` at the start records the modules with versions, the pattern count, the parser modules
  the patterns came from, the hooks, the needs and the reason text. `ingest.targeted.done` records the counts and the
  skipped hooks. `ingest.start` also carries the option. The upgrade adds `ingest.targeted.upgrade.request`,
  `.start` and `.done`.
- **Evidence record:** `options.targeted_result` holds the counts. After an upgrade, `options.targeted_history` and
  `options.targeted_upgrade` are kept.
- **Processing report:** a line per evidence such as "Targeted: Remote access (Remote access & file transfers
  v1.0.0)", followed by what was not run.
- **Exception report:** non-selected files are counted in the class **Excluded by a processing rule**, under the
  reason "Not selected by targeted processing". They are grouped with counts and bytes rather than listed per file,
  because there can be millions. The "no exclusion rules" sentence is replaced by an explanation, and a note is shown
  per evidence. **The reconciliation still balances:** every file is an item, so the count and byte checks, the scan
  record and the manifest SHA-256 all agree.
- **Exhibit details:** a "Processing scope" row shows the module versions or the upgrade history.
- **Remote access annex:** a header note from `targeted.annex_header()` (inserted in
  `features/remote_access.py::report_section`) reads: "Targeted processing: <evidence>: only Remote access & file
  transfers was analysed; N other files were listed with file-system metadata only … use Process fully before
  relying on an absence."
- **UI:** the evidence row shows a "Targeted: Remote access" chip, and the options list shows the same text.

## Process fully (upgrade)
`POST /api/cases/{c}/process/targeted/{ev}/upgrade` and the "Process fully…" button on the evidence row both use
the same flow. The option is removed from the evidence, the history is kept, and an ingest job with
`params.targeted_upgrade` is queued.
- **Disk image:** nothing is re-walked. Targeted-listed entries are re-classified with the evidence's own image
  profile (`user_first` and `triage` still list OS files), and `process()` handles only items without a hash. For the
  `full_carve` profile, file carving runs too. Metadata carving can be run through Refine.
- **Folder or extraction:** listed loose files are read from the source folder, and listed members are read from the
  case store, then analysed in place. Nested containers are expanded now.
- **No duplicates:** item ids, tags, findings and notes of items already processed stay untouched, because no rows
  are deleted. The tests check the item count, unique vpaths and that tags are preserved.

## UX
- **Sources step:** each source has a **Scope** toggle with the choices "Full processing" and "Analyse remote access
  only" (one click).
- **Options step:** a **Processing scope** card at the top offers "Full processing (default)" or "Targeted — selected
  modules only", with module checkboxes. When targeted is chosen, the card lists what will be skipped.
- **Review step:** the review states the scope.
- **Evidence tab:** the chip and the "Process fully…" button.
- **Screenshots:** `/tmp/claude-0/s/310654599290/scratchpad/redesign/targeted/{sources,options,review}-{light,dark}.png`.

## Measurements (this container: 4 shared cores, 2 workers, real NTFS through libfsntfs)
| Image | Mode | Total | Scan (walk) | Process | Finalise |
|---|---|---|---|---|---|
| NTFS, 1,004,544 entries (1M noise files, 500 LNK + Prefetch, AnyDesk logs, 1 deleted trace, 2 GB video) | targeted | **2 min 15 s** | 117 s | 4.8 s (507 files) | 12.5 s |
| same, before the commit-batching fix | targeted | 8 min 28 s | 485 s | 6.4 s | 15.8 s |
| NTFS, 100,942 entries | targeted | 15.3 s | 11.6 s | 1.8 s | 1.8 s |
| same | full (`user_first`) | 83.9 s | 43.5 s | 35.6 s (50,508 files) | 4.8 s |

**Quick triage** (`targeted_listing: "quick"`, the default for remote access), measured on the same kind of synthetic
NTFS image: 1,004,536 entries, AnyDesk logs, 1 deleted trace, 500 LNK and Prefetch files. The raw image was 40 GB
sparse (1.3 GB used). The E01 was made from the same volume shrunk to 3 GB, written by `analyser/acquire` at zlib
level 6 (80 MB). All runs used 2 workers on the same shared 4-core VM, at a load average of 6 to 10 (other agents
were running), so the absolute times are pessimistic. The quick and full rows were measured under the same load.
| Image | Listing | Total | Scan | Process | Finalise | Case items |
|---|---|---|---|---|---|---|
| raw | quick (`$MFT` reader) | **34.8 s** | 30.5 s | 3.0 s | 1.1 s | 524 (507 analysed), 1,004,536 `fs_index` rows |
| E01 (level 6) | quick (`$MFT` reader) | **37.8 s** | 34.0 s (29,700 entries/s) | 2.5 s | 1.1 s | same |
| raw | full | 181.5 s | 148.2 s | 7.1 s | 26.0 s | 1,004,542 |
| E01 (level 6) | full | 202.5 s | 176.9 s | 7.1 s | 18.2 s | same |
| raw, earlier quiet machine, libfsntfs walk | full (table above) | 135 s | 117 s | 4.8 s | 12.5 s | 1,004,544 |

Under the same load, quick triage is **5.2× faster on raw and 5.4× faster on E01** than the full listing. It is
3.9× faster than the earlier 2 min 15 s measurement, which was taken on a quieter machine. The deleted trace was
recovered and analysed in every run. The listing loop adds about 1 µs per path for pattern matching (folder-candidate
cache) plus the bulk insert. The rest of the scan is the `$MFT` reader itself (`ntfs_mft.py`, owned separately).
On a real 100 to 900 GB E01 the speed of the quick listing depends on the `$MFT` size (about 1 KB per entry) and
the image read speed, not on the size of the disk.

In every targeted run the deleted AnyDesk trace was recovered, hashed and analysed. Non-matching content was never
read: `FakeEngine.opened` is checked in the tests. The walk is the remaining cost, at about 8,600 entries/s including
SQLite inserts.

**Commit batching:** during targeted ingests, `job.py` now commits every 10,000 items or 3 s, instead of every 500
items or 1 s. That is because each commit is followed by a 0.15 s writer gap (`WRITER_GAP_S`), which had been taking
about 45% of the walk's wall time. Full processing is unchanged. The same gap costs a full image ingest of a
1M-entry volume about 4 minutes, which is worth a separate decision.

The noise files here are tiny, so the advantage over full processing on a real 100 GB disk (large documents,
pictures, mail stores, OCR) is much larger than 5×. The walk itself does not depend on file size.

## Limits and what needs real-data validation
- The patterns are path-based. Tools installed in unusual folders are found only through their distinctive log names.
  Portable AnyDesk running from `Downloads` keeps its logs in `%AppData%\AnyDesk`, so it is covered. Correlation
  evidence is selected anyway.
- On iOS full-file-system extractions, app containers are UUID folders. The module selects the container identity
  plists and `applicationState.db`, but not the UUID folder's data, unless RA-MOB's patterns name it or the iTunes
  `AppDomain-<bundle>` path is present. Use Process fully for iOS FFS if the app data is needed.
- In targeted mode, files referenced by a remote-tool log are matched against metadata only, because the content of
  non-selected files was never hashed. A name, size or path match is therefore not a content match: run Process fully
  before relying on one.
- `hash_system_files` and `store_natives_profile=all` do not cause non-selected disk-image files to be hashed in
  targeted mode (speed). A Refine "Hashing" run or Process fully does hash them.
- Quick triage: compare `fs_index` with a full listing of a real Windows 10/11 E01 (entry count, deleted entries,
  orphans, ADS-matched files). Check that "Process fully" after quick triage gives the same item tree on a real
  image. Measure on the examiner's laptop with the image on an external USB disk. Folders created for a match
  carry times and MFT ids from the listing, but not `$FILE_NAME` modified, accessed or changed times or the owner
  SID. Process fully replaces this with the folder's full file-system metadata.
- Validate on real images of Windows 10/11 with AnyDesk, TeamViewer, UltraViewer and RDP, macOS with TeamViewer,
  and Android phones (Cellebrite UFDR, AXIOM or Oxygen exports) with AnyDesk or AirDroid. Compare the selected
  file list with a full run of the same image (every remote artifact found by full processing must also be found by
  targeted processing). Also measure on a real 100 GB E01 (the walk speed depends on the image format and the disk).
