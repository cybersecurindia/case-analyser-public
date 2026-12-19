# Getting started

From an empty workstation to a processed case in MIRA Process: creating a case, adding folders, disk images, mobile extractions and arrays, choosing processing options, imaging a drive, and following the run to its exception report.

## Creating a case

Start **MIRA Process** from the Start menu or desktop shortcut. The start screen offers *New case* (Ctrl+N),
*Open case…* (Ctrl+O), the list of recent cases, and a **System readiness** panel that reports whether the OCR
engine (with its language packs), 7-Zip, Outlook PST/OST support and the processing workers are available on this
computer. A missing tool is a warning, not a failure: without 7-Zip, RAR/CAB/ISO containers are recorded as
*unsupported* with a hint; without Tesseract, scanned pages are searchable by metadata only.

*New case* opens a four-step wizard: **Case details → Evidence sources → Processing options → Review & start**. Every
step that has been reached can be revisited by clicking its pill.

![New-case wizard, step 1 "Case details": name, case number / reference, examiner, agency, unit, description and the folder in which the .case folder is created.](img/p-wiz-case.jpg)

| Field | Use |
|---|---|
| Case name (required) | the case title; the case folder is named after it (`<name>.case`) |
| Case number / reference | e.g. FIR or crime number; printed on processing reports and every examination report |
| Examiner | name / badge number of the examiner; recorded in the audit log |
| Agency, Unit | printed on reports |
| Description | offence, scope of the examination, authority |
| Case location | the parent folder; a new `.case` folder is created inside it (default `Documents\Cases`) |
| Case template | optional set-up for the crime type (keyword packs, rules, report outline, checklist; see *Case templates*) |

![Choosing a case template in the new-case wizard. Templates are starter lists to be reviewed locally.](img/p-template-wizard.jpg)

The same can be done from the command line:

```
python -m analyser create-case --workspace cases --name "My Case" --examiner "J. Smith"
python -m analyser ingest --workspace cases --case My-Case --path D:\Exports\Custodian1 --custodian "Custodian 1" --password secret
```

## Adding evidence

Step 2 of the wizard (or *Add evidence* on an existing case) collects the evidence sources. Add **one source per
device or custodian**; sources are processed one after another, in the order shown.

![Evidence sources: each folder is pre-scanned (files, folders, size, containers, file types, OCR candidates) before processing starts.](img/p-wiz-sources.jpg)

| Button | Adds | Recognised by |
|---|---|---|
| **Add evidence folder…** | a pre-extracted logical folder (user folders, mailbox exports, USB copies, phone-extraction output, chat exports); every file below it is processed, and extractions inside it are recognised as they are found | folder |
| **Add disk image…** | a forensic disk image: E01/Ex01/S01, dd/raw/.001 split, VMDK, VHD/VHDX, QCOW2, or a `.caarray` multi-disk descriptor | content (format probe) |
| **Add mobile extraction…** | a single extraction file: UFDR, CLBX, UFD/UFDX descriptor, Android ADB backup, Oxygen backup, file-system ZIP/TAR | content, not extension |
| **Backup folder…** | an iTunes/Finder backup folder (with `Manifest.plist`) or a Huawei/Honor backup folder (with `info.xml`) | the folder or its descriptor file |
| typed or pasted path + *Add* / *Add as disk image* | the same, without the file picker | - |

For each source enter an **evidence label**, the **custodian** (the person the data belongs to) and **notes**
(seizure reference, exhibit number, how it was extracted). Known passwords for encrypted archives, documents and
backups are entered on the Processing options step (one per line); they are used for this run only and are never
saved in profiles.

Before processing starts:

* a **folder** is pre-scanned: number of files and folders, total size, containers, mail stores, file types and OCR
  candidates;
* a **disk image** is probed: format, media size, segments, stored acquisition metadata and hashes, and the volumes
  with their file systems and encryption;
* a **mobile extraction** is read: detected kind, device (make, model, OS, IMEI, serial where the container records
  them cheaply), acquisition tool and extraction type, size, member count and encryption. An encrypted ADB, iTunes or
  ZIP extraction gets a password field with a **Check** button that tests the password without saving it.

The wizard warns when a folder lies inside another source (its files would be processed twice) or is already
evidence in the case. When adding to an existing case you can choose **All files** or **New items only**; with *New
items only*, files whose content (SHA-256) is already in the case are counted as "already present" and not added
again.

### Mobile extractions and backup folders

![Adding mobile extractions: a UFDR report package, an encrypted ADB backup (password checked) and an iPhone backup folder, each identified by content with device details.](img/p-mobile-sources.jpg)

The supported forms and what the case shows for each are described in *Mobile extractions*. Unsupported vendor files
(MSAB XRY, Belkasoft, Magnet AXIOM cases, MOBILedit packages, Samsung Smart Switch, Oppo/Vivo backups) are recognised
and shown with the vendor's export steps; they cannot be added as decoded evidence.

### Multi-disk arrays (RAID, LVM, dynamic disks)

Several disk images that form one volume are added as **one evidence**. In MIRA Process open the case and choose
*RAID / multi-disk…*:

1. list the member images (one path per line; first segment for E01/split raw; write `-` for a missing member);
2. *Find RAID / LVM / dynamic-disk metadata* groups the members by md array UUID, LVM volume-group UUID or LDM disk
   group and says what is missing;
3. *Create array evidence* writes `<case>/arrays/<name>.caarray` (audited `array.descriptor.create`);
4. add that file as a disk image.

For hardware RAID, which records no metadata the tool can read, enter the level, stripe (chunk) size, parity rotation,
start offset and member order, or let *Test parameters* rank candidate parameter sets by where file-system structures
are found (an investigative aid - confirm by browsing the result).

![RAID / multi-disk arrays: suggested md RAID-5 array assembled from two member images (one member missing, can be assembled degraded) and the hardware-RAID parameter form.](img/p-raid.jpg)

> **Limit:** volume systems (md RAID, LVM2, LDM, Storage Spaces detection, hardware RAID, VeraCrypt) were validated on
> synthetic images built by the tests. `docs/validation/volume-systems.md` lists the real-data checks still required
> (Windows dynamic disks, mdadm arrays on real disks, distribution LVM installs, VeraCrypt 1.26 volumes, PERC/Smart
> Array images, Storage Spaces pools).

## Processing options and profiles

Step 3 sets what processing extracts. Options apply to every evidence source added in that run. A **profile** is a
named set of options; three are built in and examiners can save their own (*Save as profile…*).

| Built-in profile | Effect |
|---|---|
| **Default** | expand every container, OCR scanned documents, copy natives into the case |
| **Fast triage** | index only (natives stay at the source), no OCR, no thumbnails, nesting depth 6 |
| **Full with OCR** | also OCR pictures and screenshots, nesting depth 16, up to 500 OCR pages per document, 120 s per page |

![Processing options: profile selector, containers & archives with safety limits and passwords, and OCR settings.](img/p-wiz-options.jpg)

### Option reference

| Group | Option | Default | Meaning |
|---|---|---|---|
| Containers & archives | Expand archives & containers | on | zip, 7z, rar, tar/gz/bz2/xz/zst, ISO, CAB, mail stores, e-mail attachments, embedded Office objects - recursively; every nested item is hashed and indexed |
| | Max nesting depth | 12 | deeper members get status `limit` |
| | Max members per container | 100,000 | raise for phone file systems (0.5-2 million files) |
| | Max expanded per file | 20 GB | total bytes expanded from one top-level file |
| | Max compression ratio | 200:1 | zip-bomb guard per member |
| | Passwords | none | tried in order for encrypted archives, documents and backups; item metadata records which password number worked, never the password |
| | Use 7-Zip / external tools | on | RAR (incl. multi-volume), CAB, ISO, WIM, ARJ, LZH …; without a tool these are recorded as *unsupported* with a hint |
| E-mail | PST/OST, mbox/Thunderbird, EML/MSG | always | opened as containers; families (e-mail + attachments) kept together; threading and duplicate detection across formats |
| Hashing & integrity | MD5, SHA-1, SHA-256; duplicates; evidence manifest | always on | computed for every file and nested item |
| OCR | OCR scanned PDFs & TIFF scans | on | pages without a text layer, image-only PDFs, multipage/fax TIFFs |
| | OCR pictures | off | screenshots and photographed documents |
| | Languages | `eng+hin` | Tesseract language packs joined with `+` (filtered to installed packs) |
| | Engine | Automatic | Tesseract, or the pip-only RapidOCR fallback (English/Chinese only) |
| | Max pages / document; timeout / page | 200; 60 s | |
| Content & storage | Case storage | self-contained | *self-contained* copies natives into the case; *index only* leaves them at the source |
| | Extract entities | on | e-mail addresses, phone numbers, URLs, IPs, IBANs, card numbers, crypto wallets, names, Indian identifiers |
| | Generate thumbnails | on | picture and document previews |
| Mobile app decoders | All / selected | all | limit decoding to chosen app decoders (audited `ingest.mobile_decoders_limited`, printed in the processing and exception reports) |
| Speech & translation | Transcribe audio & video | off | offline speech-to-text after processing (see *Speech-to-text and translation*) |
| | Translate foreign-language text to English | off | offline machine translation after processing |
| Keychain secrets | Store keychain secret values | off | GrayKey / Elcomsoft keychain items (and the secrets of *Encryption and credentials* records): by default only `[masked]`, the secret's SHA-256 and length are stored; the choice is recorded in the `ingest.start` audit entry |
| Speed | First results fast (two-phase) | off | see below |
| | Use the GPU when available | auto | a workstation setting (`<data_dir>/acceleration.json`): an NVIDIA GPU is used automatically for speech-to-text, translation and picture models when present; never required; the device used is recorded with each result. The CUDA path is unverified on real hardware |
| Performance | Workers | all CPU cores | parallel worker processes |

> **Important:** *Store keychain secret values* writes passwords and tokens from phone keychains into the case in
> clear. It is off by default. GrayKey's `passwords.txt` is a plain text file and is indexed like any document
> regardless of this option; restrict who can open such a case.

### Two-phase processing ("first results fast")

With *First results fast*, phase 1 indexes hashes, metadata, e-mail, chats, calls, contacts, app and browser
artifacts, entities and thumbnails so the case can be opened and reviewed early. OCR, the full text of very large
documents (phase 1 indexes the first 1,000,000 characters), speech-to-text and translation follow in phase 2 in the
background. While phase 2 is pending, MIRA Examine shows an orange banner (*"Deep processing not complete … search
results and counts can still grow"*) and affected items carry a badge such as *OCR pending*. Phase 2 is resumable.

`docs/validation/speed.md` records that the final case after phase 2 was verified to equal a single-phase run on a
synthetic corpus and on the demo corpus (items, text, artifacts, e-mails, entities, keyword hits, communications and
manifest hashes identical).

![The Speed options: two-phase processing and GPU use.](img/p-speed.jpg){width=62%}

> **Limit:** carving deferral to phase 2 needs a one-line change in `carve_ingest.wanted()` that the speed note
> records as not done; until then carving stays in phase 1. Equivalence was tested on synthetic and demo data only.

### Processing-time estimate

The *Review & start* step shows an estimated processing time as a range (low - high, most likely), computed from the
number and size of the top-level files per group, the worker count and separate terms for OCR, speech-to-text and
translation. Every finished run stores the ratio of actual to predicted time in `<data_dir>/throughput.json`, and
later estimates use the last 20 runs. Uncalibrated estimates are documented as reliable only to about ×0.5-×2.

![Review & start: counts from the pre-scan, the case details and a summary of the chosen options.](img/p-wiz-review.jpg)

*Create case & start processing* starts the job. Processing runs in a separate background process: the Case
Processor window can be closed; processing continues and the dashboard picks it up again when the case is reopened.

## Disk images

Disk images are opened read-only through the image engine (`analyser/image`) and are never mounted by the operating
system. Supported containers: EWF (E01/Ex01/S01 and logical L01/Lx01), raw/dd and split raw, VMDK, VHD/VHDX, QCOW2.
Partition schemes: MBR (including extended partitions) and GPT; volume systems as described under *Multi-disk
arrays*. File systems and their maturity as stated in `docs/validation/images.md`:

| Component | Status | Meaning |
|---|---|---|
| NTFS, FAT12/16/32, ext2/3/4, MBR, GPT, EWF, raw/split, VMDK, VHD/VHDX, QCOW2, BitLocker | stable | results are relied on; any validation failure blocks a release |
| exFAT, HFS+, LUKS, Volume Shadow Copies | beta | validated on small fixture images only; review results on real cases |
| APFS | experimental | listing and contents of the dfVFS APFS image match; snapshots, encryption, clones and fusion containers are not validated - confirm with another tool |
| F2FS (Android `userdata`) | experimental | own read-only reader; file-based encryption is not decrypted (hex names, ciphertext) |

> **Important:** `docs/validation/known-limitations.md` states that disk-image support is **not covered by the
> general validation suite** (which validates logical folders) and must be validated separately before it is relied
> on. The disk-image engine has its own validation runner (`validation/image_validation.py`) and the public DFTT
> reference images (Part VI).

### The image step

When a disk image is added, the wizard shows the acquisition data stored in the image, the volumes (each can be
included or excluded), key fields for locked BitLocker/LUKS/VeraCrypt volumes, the processing profile, integrity
options and how much is copied into the case.

| Image profile | User files | OS / program files | Windows artifacts | Deleted files | Carving |
|---|---|---|---|---|---|
| **Quick triage** | indexed (no OCR, no thumbnails) | listed only | parsed | listed | no |
| **User data first** (default) | fully processed | listed only (optionally hashed) | parsed | recovered | no |
| **Full** | fully processed | fully processed | parsed | recovered | no |
| **Full + carving** | fully processed | fully processed | parsed | recovered | yes: unallocated space and file slack |

"Listed only" means an item row with path, size, times and file-system metadata, but no content extraction; such
items are marked `meta.processing = 'listed_only'`, can be found with `is:listed`, and are counted in the exception
report. Operating-system and program paths are defined in one table (`analyser/ingest/system_paths.py`). An
**artifact allow-list overrides "list only"**: registry hives, event logs, Prefetch, LNK files, Jump Lists, SRUM,
Recycle Bin `$I` files, `$UsnJrnl:$J`, `$LogFile`, browser and app databases and the OS-artifact locations of macOS and
Linux are always processed. `$Recycle.Bin` is evidence, not a system path.

| Image option | Default | Meaning |
|---|---|---|
| Verify image integrity | off | re-reads the whole image and compares its hash with the hash stored at acquisition, as a separate parallel job; can be run later from the dashboard. Until then reports state "not re-verified by this tool" |
| Include volume shadow copies | off | processes Windows "previous versions" snapshots as extra volumes |
| Also hash listed-only system files | off (User data first) | MD5/SHA-256 of OS files without extraction, for hash-set matching |
| BitLocker keys / passwords | - | recovery keys or passwords per locked volume; FileVault (APFS) and LUKS use the case passwords |
| Copy file contents into the case | User files + artifacts | *All files* = fully self-contained; *None* = the image remains the source and must stay available (recorded in the case) |

Deleted entries appear in the same tree as live files with a *deleted* flag; deleted entries whose parent folder no
longer exists are placed in a virtual folder `[Orphaned files]` per volume. Alternate data streams appear as children
(`file.txt:Zone.Identifier`). The virtual path of an image item begins with the volume label, for example
`ev2:/Partition 2 (NTFS)/Users/…`.

## Mobile extractions

A phone extraction passes through the same stages a mobile forensic suite uses: container → platform detection →
logical file tree → app decoders → deleted-record recovery (SQLite WAL, journal and free pages) → artifacts → views
(Devices & apps, Conversations, Timeline, Locations…). Formats are recognised by content, not by extension.

| What you have | What the case shows |
|---|---|
| `*.clbx` (Cellebrite full file system) | the device's file system under its original paths, times from the CLBX metadata |
| UFED folder: `*.ufd` + `*.zip` (+ `*.ufdx` above several extractions) | the ZIP re-rooted to device paths, the `.ufd` values as written, and a check of the SHA-256 it records; missing files are problems |
| `*.ufdr` (Cellebrite reader report) | decoded records and files at their device paths, with a hash check of every tagged file |
| iTunes / Finder backup folder or a ZIP of it | files under `Domain/relativePath`; **encrypted backups are decrypted with the case passwords** |
| `*.ab` (`adb backup`) | `apps/<package>/…` members with their on-device path; encrypted backups decrypted with the case passwords |
| Huawei / Honor HiSuite or KoBackup backup (folder or ZIP) | app data under `data/data/<pkg>/…`, APKs, media, Huawei databases decoded into contacts, calls, SMS/MMS, calendar and notes; encrypted backups decrypted with the case passwords |
| Oxygen `.ofb` / `.ofbx` | expanded with device-path mapping; physical images inside are flagged and can be added as disk-image evidence by an examiner action |
| GrayKey / Elcomsoft / Magnet / TWRP full-file-system `.zip` / `.tar` (also `.tar.gz/.tgz/.tar.xz/.tar.bz2/.tar.zst` and split tars) | expanded, and the device detected from `build.prop`, `SystemVersion.plist` and similar |
| Xiaomi MIUI `.bak`, Magnet ACQUIRE quick image | read as ADB backup / quick image with the vendor header kept as written |
| GrayKey `keychain.plist`, Elcomsoft `keychain.xml` | `account.credential` artifacts (secrets masked unless *Store keychain secret values* is on) |
| MSAB `.xry`, Oxygen `.ofbr`, AXIOM `Case.mfdb`, MOBILedit, Samsung Smart Switch, Oppo/Vivo backups | **not readable natively**: recognised and shown with the vendor export steps |

Each container produces one **device record** (`device.info`): platform, make, model, OS and version, build, serial,
IMEI(s), phone numbers, ICCID, time zone, extraction type, tool and version, acquisition time and encryption flag.
Values are copied from the extraction as written; nothing is inferred beyond the platform.

**Acquisition hashes.** Every acquisition file of a single-file mobile extraction is hashed (MD5, SHA-1, SHA-256) by
processing, and the values are shown in MIRA Process › Evidence & activity (row › *Acquisition hashes*). The court
integrity check re-compares them with the item table.

![Evidence & activity for mobile evidence: acquisition hashes of an encrypted ADB backup, computed while processing, with its device and encryption details.](img/p-mobile-hashes.jpg)

**Passwords.** iTunes, Huawei and ADB backup passwords go into the same password list as ZIP, Office and Signal
passwords. A backup that no supplied password opens is a problem item *"Encrypted - supplied passwords did not work"*.

**Size limits.** A phone file system has 0.5-2 million files; the default *Max members per container* (100,000) stops
expansion early (status `limit`, device record still produced). Raise *Max members* and *Max expanded per file* for
mobile evidence.

> **Limit:** every Android and iOS app decoder is validated on **synthetic fixtures only**
> (`docs/validation/mobile-android.md`, `mobile-ios.md`); none has been run against a real device extraction by the
> project. The container readers (CLBX, UFD/UFDX, iTunes, ADB, Huawei, Oxygen, vendor formats) likewise list real-device
> checks still required. See Part VI.

**For Section 63 certificates** the vendor guide asks the examiner to record the vendor tool name and version, the
export settings, and the SHA-256 of every exported file, and to keep the original vendor file unchanged beside any
export.

## Forensic imaging (acquisition)

MIRA Process can make forensic images itself (*Acquire image…* in the Processor sidebar). Acquisition is a Case
Processor function and is refused in the reader edition.

| Source | How it is opened | Output |
|---|---|---|
| Physical disk (Windows `\\.\PhysicalDriveN`, Linux `/dev/sdX`, macOS `/dev/diskN`) | read-only | E01 or raw |
| Logical volume (`\\.\C:`, `/dev/sdb1`) | read-only | E01 or raw |
| Existing image (E01/Ex01/S01, raw/split, VMDK, VHD/X, QCOW) | image engine, read-only | E01 or raw (conversion / re-verification) |
| File treated as a device | read-only | E01 or raw |
| Files and folders (logical) | read-only per file, links not followed | ZIP + manifest |

The wizard has four steps: **Source → Destination & format → Case details → Review & start**.

* **E01** (EWF version 1, EnCase 6 layout; compression level 0-9; configurable segment size). Case number, evidence
  number, examiner, description, notes, drive model and serial are written to the header. **Ex01 is not written.**
* **Raw (dd)**: `name.001`, `.002` … segments.
* **Logical ZIP** (instead of AD1/L01): ZIP64, original folder structure, NTFS time fields, a `manifest.csv` with
  path, size, MD5/SHA-1/SHA-256 and times inside and beside the ZIP.
* **Hashes**: MD5, SHA-1 and SHA-256 computed while reading.
* **Bad sectors**: a failed read is retried, then read sector by sector; sectors that still fail are zero-filled,
  merged into ranges, written to the E01 error section and listed in the log.
* **Verification** (on by default): the finished image is re-opened - E01 with libewf (an independent
  implementation) - every byte is re-read and the hashes compared; for E01 the stored hashes and media size are also
  compared. A failed verification is shown in red and the image is not added to a case.
* **Acquisition log** beside the image, never overwritten: `name.E01.txt` (FTK-Imager-like text), `name.E01.pdf` and
  `name.E01.json`. Every run is also appended to a hash-chained register `<workspace>/acquisitions/register.jsonl`;
  when a case is chosen, `acquire.start` and `acquire.<status>` rows go into the case audit trail and the verified
  image can be added as evidence.
* **Safety checks** before start: elevated rights for disks and volumes (the application explains how to restart as
  Administrator and never elevates itself), and warnings when the source is the running system disk or a read-write
  mounted volume.

![Acquisition review step: source, output, format, hashes and case details, with a warning to read before starting.](img/p-acquire-review.jpg)

![Acquisition finished: MD5, SHA-1 and SHA-256 from acquisition and from verification by re-reading the image with libewf; result and log path.](img/p-acquire-result.jpg)

> **Limit:** all acquisition tests ran on synthetic data on Linux (`docs/validation/acquisition.md`). Windows
> physical-drive access (drive listing, `\\.\PhysicalDriveN` reads, Administrator detection), macOS devices, failing
> disks (simulated only), disks over 2 TiB / 4Kn / NVMe, and opening the produced E01 in EnCase, FTK Imager, X-Ways
> and Autopsy have **not been verified**. There is no resume of an interrupted acquisition. Validate on Windows with a
> hardware write-blocker and compare hashes with FTK Imager before court use.

## Monitoring processing

After *Start*, the case dashboard shows the run. Its tabs are **Processing**, **Evidence & activity**, **Problem items**
and **Processing log**; the header offers *Add evidence*, *Export processing report* and *Open in MIRA Examine*.

![Live processing view: overall progress, queue of evidence sources, throughput, items and data processed, problem items.](img/p-live.jpg)

* **Processing** - progress of the current source (phase scan → process → finalise), throughput, items processed,
  data processed, problem items, queue (*Pause queue*, *Cancel current*), and when finished a summary: items, containers
  expanded, nested items, e-mails, OCR documents/pages, source data, duplicates, processing time, and the list of items
  that could not be fully examined.
* **Evidence & activity** - one row per evidence source: label, custodian, path, items, size, duration, manifest
  SHA-256, nested items, containers, duplicates, throughput, options used, the job phases with their durations, the
  acquisition hashes of mobile files, and *View log*.
* **Problem items** - every item recorded but not fully examined, filterable by status (*Encrypted*, *Damaged*, *Limit
  reached*, *Unsupported*, *Error*) and evidence, with path, size, depth and reason. Nothing is skipped silently.
* **Processing log** - the job log of each source with filters (all / warnings & errors) and *Follow*.

![Evidence & activity: one evidence source expanded, with manifest SHA-256, counts, options and the job phases with their durations.](img/p-evidence.jpg)

![Processing complete: 466 items ready for examination, with the two items that could not be fully examined listed with their reasons.](img/p-dashboard.jpg)

![Problem items: a damaged ZIP and an encrypted 7z, each recorded in the case with the reason.](img/p-issues.jpg)

![Processing log of one evidence source.](img/p-log.jpg)

### The exception report

*Tools › Exception report…* in MIRA Examine (and the processing report in MIRA Process) produces the formal
accounting of every item that was not fully processed, in CSV, Excel, HTML or PDF, with a **reconciliation**: per
evidence and for the case, the top-level files found at scan = processed OK + processed with exceptions + problem items
by status + not processed + excluded + other, computed independently by count and by bytes and compared. Every
generated file is audited (`report.exceptions`) with its SHA-256; the same case state and generation time give
byte-identical files.

For disk images, items that are not files of the live file system - the virtual *[Unallocated clusters]* item of
each volume, carved files, file slack, metadata-carved entries, volume shadow copy and recovered APFS objects - are
**derived items**: they are not counted as source files but reconciled on their own lines, category by category,
against the totals recorded at scan time. Alternate data streams are counted but left out of the byte check (their
size is only known once the stream is read); the note states how many and how many bytes. Cases processed before
this method get one legacy byte check that excludes only the unallocated-clusters items and the streams, and says so.

![Processing exception report: totals, reconciliation by evidence source (source files, extracted items, complete, with exceptions, not processed, result) - here including a synthetic disk image whose derived items (unallocated clusters, carved files) are reconciled on their own line - and exceptions by reason with the suggested action; CSV, Excel and PDF exports.](img/p-exceptions.jpg)

### Re-processing, retry and resume

* **Re-process** (Evidence & activity › an evidence › *Re-process*) runs the analysis again on the material already in
  the case - the source is not scanned again - for *every item* or *problem items only*, optionally with OCR of scanned
  documents, OCR of pictures and identifier extraction. Item ids, findings, tags and review coding are kept.
* An interrupted disk-image ingest can be resumed; a stopped phase 2 is re-queued.
* **Refine** runs processing steps later on an evidence item or a selection (see *Carving and recovery*).

![Re-process dialog: runs the analysis again on material already in the case; item ids, findings, tags and coding are kept.](img/p-reprocess.jpg)

When processing is finished, *Open in MIRA Examine* opens the case for examination.
