# Overview

What Case Analyser is, its two editions, the design principles that make its results traceable, what it needs to run, how it is installed and kept up to date, and the state of licensing.

## About this document

This manual describes Case Analyser as it exists in the source code at the commit printed on the title page. It is
generated from Markdown chapters kept in the repository (`docs/manual/src/`) by `docs/manual/build_manual.py`, so it
can be rebuilt whenever the product changes.

The primary sources for every statement are the project's own documents: the architecture and format contracts in
`docs/*.md`, one validation note per feature in `docs/validation/*.md`, the plugin SDK in `docs/plugins/README.md`,
the feature registry in `analyser/features/__init__.py` and the user-interface definitions in `web/src`. Where those
sources say a function has been tested only on synthetic data, has not been tested on Windows, or is an investigative
aid rather than a result, this manual repeats that statement. It does not add capabilities that are not in the code.

### Conventions

| Convention | Meaning |
|---|---|
| **Case Processor** / **Case Examiner** | the two desktop applications (see *Introduction* and *Editions*) |
| `Tools › Court readiness…` | a menu path in the application; `›` separates menu levels |
| *More views* | the "…" button at the bottom of the Case Examiner's left-hand rail, which lists every page that does not have its own rail icon |
| `code` | a file name, folder, option name, API path or command |
| DERIVED | data computed by the tool from the evidence (for example a translation or a similarity group). Derived data is labelled as such in the interface and in reports and never replaces the original |
| "synthetic data only" | the validation note for the feature states that it was tested only on data generated for the tests, not on real seized material |

> **Note:** Screenshots were taken from fictional demonstration cases (for example "Operation Silver Harbour",
> generated with `python -m analyser demo-data`). Every name, number, e-mail address and message shown in them is
> invented. Some screenshots show file paths of the development machine on which they were made.

### Call-out boxes

> **Note:** background information or a cross-reference.

> **Limit:** a documented limitation of the feature. Read these before relying on a result in a report.

> **Important:** a rule that affects the integrity of evidence or the validity of a report.

## Introduction

Case Analyser is a forensic indexing and examination tool built for Indian law-enforcement digital forensics units. It
takes evidence handed over after seizure - logical folders, forensic disk images, mobile extractions and backups -
processes it into a **self-contained case**, and gives examiners the tools to search it, review it, record findings
and produce court documents.

The product consists of two Windows desktop applications that share one engine:

| Application | Purpose |
|---|---|
| **Case Processor** | creates cases, adds evidence (folders, disk images, mobile extractions, backup folders, multi-disk arrays), sets processing options, runs and monitors processing, acquires forensic images, and hands the case to Case Examiner |
| **Case Examiner** | opens a case and provides the examination interface: search and filters, file tree, viewers, timelines, conversations, maps, persons, artifacts, tags, findings, review, reports and the court workflow |

Both applications are desktop windows (pywebview on Microsoft Edge WebView2 on Windows). Internally each window talks
to a local web server bound to `127.0.0.1` on a per-launch port with a per-launch access token; nothing is exposed to
the network. The same engine can also be run from source on Linux or macOS (`./start.sh` serves the interface at
`http://127.0.0.1:8765`), which is how it is developed and tested.

![Case Processor start screen: new case, recent cases and the system-readiness panel (OCR engine, 7-Zip, Outlook PST/OST support, worker count).](img/p-start.jpg)

### What the tool does, in one page

| Area | What exists in the code |
|---|---|
| Intake | logical folders; disk images (E01/Ex01/S01, raw/dd/split, VMDK, VHD/VHDX, QCOW2); logical images (AD1, L01); mobile extractions (UFDR, CLBX, UFD/UFDX, iTunes/Finder backups, ADB backups, Huawei/Honor backups, Oxygen OFB/OFBX, file-system ZIP/TAR); multi-disk arrays (md RAID, LVM2, Windows dynamic disks, hardware RAID parameters) |
| Processing | MD5, SHA-1 and SHA-256 of every file and nested member; signature-based type detection; recursive expansion of archives, mail stores, e-mails and embedded objects with safety guards; text and metadata extraction; OCR (Tesseract, English and Hindi); entity extraction including Indian identifiers; app decoders for Android and iOS; Windows, macOS and Linux OS artifacts; optional speech-to-text and machine translation |
| Disk images | file systems NTFS, FAT12/16/32, exFAT, ext2/3/4, HFS+, APFS (experimental), F2FS (experimental); BitLocker, LUKS and VeraCrypt unlocking with supplied keys; volume shadow copies; deleted files; metadata carving; file carving; raw (physical) search |
| Examination | full-text search with Boolean, phrase, proximity, fuzzy and sounds-like operators; facets; file tree; native viewers, text and hex views with data-structure templates; timeline and super timeline; conversations; locations; persons and co-location; communications graph; pictures with look-alike groups and optional face clustering; threat analysis (YARA, Sigma, IOC lists); file provenance |
| Review and court | tags, key evidence, findings, fact chronology, review batches and coding, technology-assisted review, redaction and productions, peer review, case diary, court reports (HTML, PDF, Word), technical details of exhibits, Section 63 BSA certificate draft, DSC signing and verification, data export, portable cases |
| Integrity | content-addressed case store, evidence source manifests, tamper-evident audit hash chain, integrity panel, validation suites |

## Editions: Case Processor and Case Examiner

The engine has two editions, defined in `analyser/edition.py`.

| Edition | Installer | Contains | Typical user |
|---|---|---|---|
| **full** (default) | `CaseAnalyserSetup.exe` | Case Processor + Case Examiner | the forensic unit that processes evidence |
| **reader** | `CaseExaminerSetup.exe` | Case Examiner only, licence-free | investigating officers, prosecutors, second examiners who only review a case |

The edition is selected by the environment variable `CASE_ANALYSER_EDITION` or by a marker file `edition.txt`
(containing the word `reader`) next to the application; the reader installer writes that file. Installing the
reader over a full installation keeps the full edition; installing the full edition over a reader upgrades it.

### What the free reader edition can and cannot do

The reader edition opens any case, full or portable. It refuses, with the message *"Not available in the free Case
Examiner (reader edition): creating cases, adding evidence and processing require Case Processor"*, every request in
the `READER_BLOCKED` list:

| Refused in the reader edition | Reason |
|---|---|
| creating a case, adding evidence, processing information and reports, pre-scan | processing is a Case Processor function |
| processing rules (automation) management endpoints | processing configuration |
| hash-set library management and hash-set matching | matching is a processing step |
| watch-list management and matching | shared intelligence store |
| carving signature libraries (global and case) | processing configuration |
| App Finder detection and accepting a candidate | detection is processing; accepting writes parsed records |
| forensic imaging (acquisition) | Case Processor only |
| extracting a physical image found in an Oxygen backup as new evidence | adds evidence |
| threat-library management (YARA, Sigma, IOC lists) and threat scans | processing step |
| installing, enabling and running plugins (including report and action plugins) | plugins are code |

Two policy switches at the top of `analyser/edition.py` decide how much the reader may annotate:

* `READER_CAN_ANNOTATE = True` (as shipped): in cases that are **not** read-only, the reader may still tag, bookmark
  and write reports. Set it to `False` to make the reader strictly read-only for every case; even then a second
  examiner can record a **peer review** (the `/qa/reviews…` endpoints stay allowed, `READER_REVIEW_ALLOWED`).
* `READER_CAN_EXPORT_PORTABLE = True` (as shipped): the reader may produce a portable case from a case it has open.

### Read-only cases

Independently of the edition, a case marked read-only (`case_info.read_only = 1`, which every **portable case** is)
is protected by the `ReadOnlyGuard` middleware. The guard is **default-deny**: every non-GET request under
`/api/cases/{id}/` is refused with HTTP 403 and the message *"This is a read-only portable case - it cannot be
changed. Open the original case to tag, bookmark or report."*, unless its path is in the `READ_ONLY_ALLOWED` list.
That list contains only operations that read, compute, or write a file outside the case data:

| Allowed on a read-only case | Allowed on a read-only case (continued) |
|---|---|
| search, connection-graph queries, search-term report (computed) | legacy HTML summary report (returned or saved to a file the user picks) |
| saving a native to a file the user picks | zip export of natives with a hash manifest |
| integrity verification jobs; cancelling those jobs | producing another portable case (and its preview) |
| verifying a digital signature of a file under `exports/` | person-profile, co-location, key-evidence and super-timeline exports |
| data-export plan, start, cancel and resume | App Finder preview with an edited mapping (computes only) |
| technical details of exhibits export | |

Because the list is default-deny, a new endpoint that changes data is blocked for read-only cases unless a developer
adds it to the allow-list. The audit trail and the job log are still appended for read-only cases: they record
access, they are not case content.

## Design principles

### Self-contained, portable cases

A case is a folder `<name>.case/` that holds everything needed to examine it:

| Path | Content |
|---|---|
| `case.db` | SQLite database (WAL mode): items, full-text index, parsed artifacts, entities, tags, findings, audit log and the tables of every feature |
| `store/pack-*.dat` | content-addressed store: the native bytes of every file and every nested member, deduplicated, zstd-compressed in chunks for random access, append-only |
| `exports/` | every report, certificate, export and signed file the case produces |
| `manifest.json` | tool version, evidence manifest hashes and pack sizes |

With the default option *store natives* the source evidence can be disconnected after processing; previews,
exports and reports read only from the case store. The option *index only* (the *Fast triage* profile, or the
*None* copy profile for disk images) leaves the natives at the source; the case records that it is then **not
self-contained**. A **portable case** (see *Portable cases*) is a new, read-only case folder holding only selected items, which
any Case Examiner, including the free reader, can open.

### Integrity and a tamper-evident audit trail

* Every file and every extracted member is hashed (MD5, SHA-1, SHA-256) while it is processed.
* Each evidence source gets a **source manifest SHA-256**: the SHA-256 over the sorted lines
  `relative path TAB size TAB SHA-256` of every original file.
* Every examiner action is written to the case **audit log**, and every audit row is sealed into a **SHA-256 hash
  chain** (`analyser/core/audit_chain.py`): each row's hash covers its canonical JSON and the previous row's hash.
  Changing, deleting, re-ordering or inserting a sealed row breaks the chain and is detected by verification.
* Every produced file (report, certificate, export, Excel workbook) is hashed and the hash is recorded in the audit
  log.

> **Limit:** the audit log is *tamper-evident, not tamper-proof*. Someone with write access to `case.db` who
> recomputes the whole chain after a change is detected only by comparing with a chain head held outside the case
> folder (printed in reports, certificates, validation reports and `manifest.json` copies). Keep a copy of the chain
> head with the case papers (`docs/validation/known-limitations.md`).

### Nothing is skipped silently

An item that cannot be fully processed - encrypted with an unknown password, damaged, of an unsupported type, or
stopped by a safety limit - is still recorded in the case with a status (`encrypted`, `corrupt`, `unsupported`,
`limit`, `error`) and a reason. These items are listed on the Processor's *Problem items* tab and in the formal
**exception report** with a reconciliation of every source file (see *Monitoring processing*).

### Evidence is never modified

Disk images are opened read-only and never mounted by the operating system. Natives are read from the case store.
Every feature follows the same forensic rules (`docs/FEATURES_B1.md`): never modify item or artifact data; label
derived values as derived; let everything an examiner sees trace back to an item id, its virtual path and SHA-256
and, where relevant, an offset or record locator.

### Offline operation

Processing and examination need no network. The optional components that use models - speech-to-text, translation,
face clustering, the AI assistant - download their model files only when the examiner installs them, verify each
file against a SHA-256 pinned in the code, and then run fully offline. Digital-signature verification is offline
(certificate revocation is therefore not checked, and the result says so). Automatic updates use the network and
can be switched off or pinned (see *Installation and automatic updates*).

### No GPL code in the product

Case Analyser's own parsers for file systems, mobile containers, AD1, EWF writing, volume systems and Sigma were
written from public format documentation. GPL-licensed projects were at most read as documentation; GPL tools
(for example `mkfs.f2fs`, `mdadm`, `cryptsetup`) are used only in tests when installed and are not shipped or
called by the product. PyKCS11 (GPL) is not used for DSC tokens; pySigma (LGPL) is not used; pytsk3 / The Sleuth Kit
is not used. Appendix E summarises the third-party components and their licences.

## System requirements

| Item | Requirement (from `docs/WINDOWS_SETUP.md` and `docs/INSTALLER.md`) |
|---|---|
| Operating system | Windows 10 or Windows 11, 64-bit. Linux and macOS are used for development (run from source) |
| Processor | 4 or more cores recommended; processing uses one worker per CPU core by default |
| Memory | 8 GB or more |
| Disk | SSD recommended; free space about the size of the data to be processed, plus about 1.2 GB for the installation |
| Runtime | a private Python 3.12 is installed by the setup program (Python 3.11 or later when running from source) |
| Browser engine | Microsoft Edge WebView2 Runtime (included in Windows 11; installed by setup if missing). Without it the application opens in the web browser instead |
| Optional tools | Tesseract OCR with English and Hindi language data, and 7-Zip - both installed portably by setup |
| Optional GPU | an NVIDIA GPU with the user's own driver/CUDA installation speeds up speech-to-text and translation; never required |

> **Tip:** add a Windows Defender exclusion for the case folder; real-time scanning of every write slows
> processing noticeably (`docs/WINDOWS_SETUP.md`). The demonstration data set contains a harmless fake `.exe` stub that
> Defender may flag.

## Installation and automatic updates

### Setup programs

| File | Edition | Installs |
|---|---|---|
| `CaseAnalyserSetup.exe` | full | Case Processor + Case Examiner |
| `CaseExaminerSetup.exe` | reader | Case Examiner only (`edition.txt` = `reader`) |

Both are the same small program (about 2.3 MB) with the edition built in. Double-clicking it installs for the
current user, without administrator rights, Git or a system Python, and starts the application. A console window
shows numbered steps; everything is logged to `%LOCALAPPDATA%\CaseAnalyser\setup.log`. At the end it prints
**SETUP FINISHED SUCCESSFULLY** or **SETUP DID NOT FINISH** with the reason.

| Step | What is installed | Source |
|---|---|---|
| 1 | checks: 64-bit Windows, writable folder, free space | - |
| 2 | application files | source archive of the requested commit from GitHub |
| 3 | private Python 3.12 (`<folder>\runtime\python`) and environment (`<folder>\.venv`) | NuGet `python` package |
| 4 | Python libraries (`requirements.txt`) | pypi.org |
| 5 | portable 7-Zip and Tesseract OCR in `<folder>\tools` | GitHub releases (installers are unpacked, not executed) |
| 6 | OCR language data: English, Hindi, orientation/script | `tesseract-ocr/tessdata` 4.1.0 |
| 7 | WebView2 runtime, only if missing | Microsoft bootstrapper, Authenticode signature checked |
| 8 | `edition.txt`, shortcuts, uninstall entry, auto-update task (or `pinned.txt`) | - |
| 9 | final check, then the application starts | - |

Every third-party download is pinned in `windows/versions.json` by version, URL, minimum size and SHA-256; a file that
does not match is discarded. The documented estimates (not yet measured on Windows) are 5-15 minutes and about
270 MB downloaded on a first run, about 1.2 GB on disk. Running the setup again repairs or updates in place.

Setup writes only to the install folder (default `C:\CaseAnalyser`), to `%LOCALAPPDATA%\CaseAnalyser` (logs, status
files, download cache), to the Start menu and desktop (shortcuts), to the per-user uninstall key, and - when
automatic updates are on - to Task Scheduler (*Case Analyser Auto-Update*). It changes no PATH, installs no service and
writes no machine-wide registry key.

Command-line options:

```
CaseAnalyserSetup.exe [/quiet] [/dir=<folder>] [/noshortcuts] [/noupdate] [/version=<ref>] [/nolaunch] [/payload=<folder>]
```

| Option | Effect |
|---|---|
| `/quiet` | no prompts, application not started; for scripted installs (the exit code tells the result) |
| `/dir=D:\CaseAnalyser` | install folder |
| `/noshortcuts` | no desktop shortcuts (Start-menu entries are always created) |
| `/noupdate` | no auto-update task; writes `pinned.txt` so the version never changes |
| `/version=<branch, tag or commit>` | install exactly this version and pin it (implies `/noupdate`) |
| `/nolaunch` | do not start the application at the end |
| `/payload=<folder>` | offline files folder (default: `payload` next to the exe) |

The same script also runs without the exe, as one PowerShell line (`irm …/windows/install.ps1 | iex`); its options are
then environment variables (`CA_EDITION`, `CA_DIR`, `CA_REF`, `CA_NO_AUTOUPDATE`, `CA_NO_SHORTCUTS`, `CA_QUIET`,
`CA_PAYLOAD`, `CA_REPO`).

> **Limit:** the setup exes are **not code-signed** in the repository build; Windows SmartScreen shows "Windows
> protected your PC" for a downloaded copy (*More info › Run anyway*). Signing with the organisation's certificate is
> a documented build step (`docs/RELEASE.md`). `docs/INSTALLER.md` also states that the exe itself, the
> private-Python/portable-tools path end to end, WebView2 installation, the uninstall script and the zip-based
> updater have **not yet been run on real Windows**; one full install and uninstall on clean Windows 10 and 11
> machines is required before distribution.

### Offline (air-gapped) installation

`windows\make-offline-bundle.ps1 -Out <folder> -Ref <commit or tag>`, run on a computer with internet access, fills
`<folder>\payload\` with every pinned file (checked against its SHA-256), the application source zip, the full WebView2
installer and all Python wheels (roughly 600 MB, estimated). Copy the folder with the setup exe to the offline
computer and run the exe; files found in `payload\` are used instead of the internet. Use `/noupdate` there.

### Automatic updates and channels

Without `/noupdate` or `/version`, a hidden scheduled task (*Case Analyser Auto-Update*, `windows/update.ps1`) checks
every 15 minutes and at sign-in. When there is a new version it installs it, installs any new libraries, runs the quick
tests and shows a Windows notification (*"Case Analyser updated - …"* or *"tests FAILED"*). Logs:
`%LOCALAPPDATA%\CaseAnalyser\update.log`; last result in `update-status.json`. Update immediately with *Start menu ›
Case Analyser › Update Case Analyser now*; disable the task in Task Scheduler.

| Channel | How it is selected | What is installed |
|---|---|---|
| `stable` | a file `channel.txt` containing `stable` in `%LOCALAPPDATA%\CaseAnalyser\` (or in the install folder) | only tagged releases `vMAJOR.MINOR.PATCH` (no pre-releases), the newest by version number |
| branch (default) | no `channel.txt` | the newest commit of the installed branch (`main` by default) - development builds |
| pinned | `pinned.txt` in the install folder (written by `/noupdate` or `/version=`) | nothing; the installation never changes |

To unpin, delete `<folder>\pinned.txt` or run setup again without those options.

> **Important:** for casework the documented recommendation (`docs/RELEASE.md`, `docs/validation/sop.md`) is the
> **stable** channel or a **pinned** installation, and installing a new release only after its validation report has
> been signed off. For a review panel, install a pinned build (`/version=<commit or tag>`) so every reviewer sees the
> same version. At the time of this documentation no release tag (for example `v1.0.0`) had been created
> (`docs/RELEASE.md` §"What still needs a person").

### Version information

The single source of the version is `analyser/core/version.py` (`__version__`, currently **1.0.0**). The string
printed in *Help › About*, `/api/version`, reports, export manifests, certificates, validation reports,
`manifest.json` and every sealed audit row is `TOOL_VERSION` = `__version__` or `__version__+<git commit>` (with
`.dirty` when the source had uncommitted changes), so every output names the exact build that produced it.

### Uninstalling

*Settings › Apps › Case Analyser*, or *Start menu › Case Analyser › Uninstall Case Analyser*. The uninstaller removes
shortcuts, the update task, the uninstall entry, the download cache and the install folder. **Cases are kept**:
`Documents\Cases` is never touched, and `<folder>\cases` stays unless `-RemoveCases` is given to `uninstall.ps1`.

### Running from source (Linux, macOS, development)

```
./setup.sh
./start.sh                       # http://127.0.0.1:8765
python -m analyser processor     # Case Processor window (pywebview)
python -m analyser examiner      # Case Examiner window
python -m analyser demo-data --out ./demo_data      # fictional "Operation Silver Harbour" data set
```

## Licensing

Licensing is not yet implemented. `analyser/edition.py` contains one function, `licence_ok()`, documented as *"the ONE
place where the customer's licensing will plug in"*. It is consulted only by the Case Processor entry point and the
evidence-adding endpoint; Case Examiner never calls it, so examination stays licence-free. In this version it always
returns `True`, and the message *"Case Processor is not licensed on this computer."* is defined but never triggered.

> **Note:** this chapter is a placeholder until the licensing mechanism is delivered. Commercial terms, licence
> files and activation are outside the scope of the code documented here.
