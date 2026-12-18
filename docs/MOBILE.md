# Mobile extractions — overview

How a phone extraction travels through Case Analyser, the same pipeline a mobile forensic suite uses:

```
container  ->  platform detection  ->  logical file tree  ->  app decoders  ->  deleted-record recovery  ->  artifacts  ->  views
(CLBX, UFD,     (device.info:          (device / logical    (structure-     (SQLite WAL / journal /       (chats, calls,   (Devices & apps,
 iTunes, ADB,    model, OS, IMEI,       paths + original     matched,        freelist)                     contacts, ...)   Conversations,
 FFS zip/tar,    tool, extraction)      times)               Android / iOS)                                                Timeline, Map ...)
 UFDR)
```

| Stage | Where | Documentation |
|---|---|---|
| Containers (this page) | `analyser/ingest/logical/{clbx,ufd,itunes_backup,adb_backup,mobile_detect,ufdr}.py`, dispatch `analyser/ingest/containers.py`, recognition `analyser/extract/sniff.py` | `docs/validation/mobile-containers.md` |
| Decoder context, SQLite sidecars, selective decoding | `analyser/extract/parsers/mobile/__init__.py`, `analyser/extract/sqlite_sidecars.py` | `docs/validation/mobile-plumbing.md` |
| App decoders | `analyser/extract/parsers/mobile/{android,ios}/` | `docs/validation/mobile-ios.md` (and the Android counterpart) |
| Cellebrite reader reports (UFDR) | `analyser/extract/parsers/ufdr`, `analyser/features/phone.py` | `docs/FORMATS.md` |
| Devices & apps view | `analyser/features/devices.py`, `web/src/features/devices/` | `docs/validation/mobile-devices-ui.md` |

## Adding a phone extraction as evidence

A phone extraction can be added in three ways; in every case the format is recognised by its **content**, not its
extension:

1. **A single extraction file** (Case Processor → Add evidence → **Add mobile extraction…**, or the empty-state
   button **Browse for a mobile backup…**, or a typed / pasted path). The picker's first filter lists the supported
   files (`*.ufdr *.clbx *.ufd *.ufdx *.ab *.ofb *.ofbx *.ofbr *.zip *.tar *.tgz *.tar.gz *.tar.xz *.tar.bz2 *.bak
   *.plist`); "All files" shows everything. The file itself is the evidence (`evidence.options.kind = 'file'`,
   `evidence.source_root` = the file). For a `.ufd` / `.ufdx` descriptor, the extraction files it names **beside it**
   (same folder or below) are part of the same evidence: they are added as items with their paths relative to the
   descriptor's folder; other files in that folder are not. Files a descriptor names outside its folder are expanded
   by the descriptor (as before) and are hashed too.
2. **An iTunes / Finder or Huawei / Honor backup folder** (**Backup folder…**, or pick its `Manifest.plist` /
   `info.xml`): added as a folder and flagged as a mobile backup (`evidence_source.kind = 'mobile_backup_folder'`).
3. **A folder that contains extractions** (**Add evidence folder…**): unchanged — everything below is recognised as
   it is found.

Before adding, the wizard reads the file (`POST /api/process/mobile-probe`, `analyser/ingest/file_evidence.py`):
detected kind, device (make, model, OS, IMEI, serial where the container records them cheaply: UFD/UFDX values, CLBX
markers, UFDR `report.xml` metadata, iTunes `Info.plist` / `Manifest.plist`, Huawei `info.xml`, `build.prop` /
`SystemVersion.plist` in a ZIP/TAR), acquisition tool and extraction type, size, member count, and **encryption**.
An encrypted ADB / iTunes / ZIP extraction gets a password field on its card; **Check** tests the password
(it is added to this run's password list only and never saved). Unsupported vendor files (XRY, Belkasoft, AXIOM,
...) are named with the export steps and cannot be added.

**Acquisition hashes**: every acquisition file is hashed (MD5, SHA-1, SHA-256) by the normal processing; the values
are copied into `evidence_source.files` when processing finishes and shown in Case Processor → Evidence & activity
(row → "Acquisition hashes"). `GET /api/cases/{c}/evidence/{id}/source` returns them. The court integrity check
(`analyser/features/court.py check_evidence`) re-compares them with the item table; the evidence manifest
(`manifest_sha256`) covers them like any top-level file. Duplicate detection, re-process, retry, resume, portable
case and the viewer's "original source file" work for single-file evidence as for folders.

Every supported form:

| What you have | What the case shows |
|---|---|
| `*.clbx` (Cellebrite full file system) | the device's file system under its original paths (`private/var/mobile/...`), times from the CLBX metadata |
| UFED folder: `*.ufd` + `*.zip` (+ `*.ufdx` above several extraction folders) | the ZIP re-rooted to device paths (`Dump/data/data/x` → `data/data/x`), the `.ufd` values (device, tool, times as written) and a check of the SHA-256 it records; missing files are problems |
| `*.ufdr` (reader report) | decoded records + files at their device paths (existing UFDR support) |
| iTunes / Finder backup folder (`Manifest.plist`, `Manifest.db`, `00/…`) or a ZIP of it | files under `Domain/relativePath` below `Manifest.plist`; **encrypted backups are decrypted with the case passwords** |
| `*.ab` (`adb backup`) | `apps/<package>/…` members with their on-device path in the item metadata; encrypted backups decrypted with the case passwords |
| Huawei / Honor HiSuite or KoBackup backup folder (`info.xml`, `*.db`, `<pkg>.tar[.N]`, `<pkg>.apk`, media) or a ZIP of it | app data under `data/data/<pkg>/…`, APKs under `data/app/`, media under `storage/…`, Huawei's own databases under `huawei_backup/db/` decoded into contacts, calls, SMS/MMS, calendar and notes; **encrypted backups are decrypted with the case passwords** (scheme unverified against real backups: `docs/validation/huawei-backup.md`) |
| GrayKey / Elcomsoft / Magnet / TWRP full-file-system `.zip` / `.tar` | expanded as usual + the device detected from `build.prop` / `SystemVersion.plist` / commcenter / packages |
| Xiaomi MIUI `.bak` (MIUI text header + `ANDROID BACKUP` stream) | as `.ab`; the header lines are kept as written in `meta.adb_backup.vendor_header`, and a `descript.xml` beside the file adds device / MIUI version / date (header layout unverified) |
| Magnet ACQUIRE quick image (ZIP or folder with `image_info.txt`, `adb-data.tar`, `sdcard/`, `Agent Data/`) | `image_info.txt` values (as written) in the device record; `sdcard/…` members carry `/sdcard/…`; `adb-data.tar` members carry package + on-device path; `Agent Data/*.db` marked as agent copies (decoded by structure) |
| GrayKey output (`files_full.zip`, `keychain.plist`, `mem.zip`, `passwords.txt`, PDF) | `files_full.zip` as a full file system (tool "GrayKey", inferred from the file name); `keychain.plist` → `account.credential` artifacts; `mem.zip` flagged as process memory |
| Elcomsoft EIFT (`data.tar`, `system.tar`, `keychain.xml`) | tars as an iOS full file system (tool inferred when `keychain.xml` is beside them); `keychain.xml` → `account.credential` artifacts |
| Belkasoft iOS `.tar` (with keychain) | as any iOS tar; keychain plists inside are read as above |
| `.tar.gz` / `.tgz` / `.tar.xz` / `.tar.bz2` / `.tar.zst` | expanded, and the device detected, like a plain `.tar` |
| Split tars `name.tar.0, .1, …` or `name.tar.001, .002, …` | the first part reads all parts in order as one stream (each part is still hashed as its own item); a missing part marks the container damaged and names the part |
| MSAB `.xry` / `.xrycase`, Oxygen `.ofbr`, AXIOM `Case.mfdb` / portable case, MOBILedit package / backup, Samsung Smart Switch, Oppo / Vivo backups | **not readable natively**: recognised and shown with the vendor export steps below (wizard, processing log, problem list bucket "Unsupported — vendor mobile format") |

**Keychain secrets**: keychain items become `account.credential` artifacts with class, service, account, access
group, server, label and times. The secret value is stored only when the examiner enables the processing option
`include_secrets` (recorded in the `ingest.start` audit entry); by default the artifact holds `[masked]`, the
secret's SHA-256 and its length. Keychain files are not added to the full-text index. GrayKey `passwords.txt` is a
plain text file and IS indexed like any document: restrict who can open the case, and copy any passwords that matter
into the case password list deliberately. `mem.zip` is volatile process memory, not the device file system.


**Passwords**: put iTunes, Huawei (HiSuite / KoBackup) and ADB backup passwords in the evidence's password list (the same list
used for ZIP / Office / Signal). Each password is tried in order; the item metadata says which one worked
(`decrypted with case password #n`), never the password itself. A backup no password opens is a problem item
"Encrypted — supplied passwords did not work".

**Limits**: a phone file system has 0.5–2 million files; the default `max_members` (100,000) stops expansion early
(status `limit`, device record still produced). Raise `max_members` and `max_expand_bytes` for mobile evidence.

## The device record

Each container produces ONE `device.info` artifact and the same values as `meta.mobile_device` on the container
item: platform, make, model, device name, OS + version, build, serial, IMEI(s), phone numbers, ICCID, time zone,
extraction type, tool + version, container (+ version), acquisition time, encrypted flag, and for detected dumps
`value_sources` (which member each value came from). Values are copied from the extraction as written; nothing is
inferred beyond the platform.

## Plumbing the lead must wire (owned by worker / job)

1. **Container artifacts** — `ChildSink.artifacts` (containers.py) holds the `device.info` record. In
   `analyser/ingest/worker.py::process_task`, after `expand(...)` and next to the `item_meta` merge:

   ```python
   if getattr(sink, "artifacts", None):   # container-level records (mobile device.info)
       res["an"]["artifacts"] = (res["an"].get("artifacts") or []) + sink.artifacts
   ```

   `job.handle` already writes `an["artifacts"]` for any item, containers included (verified in a simulation: the
   Devices summary then lists CLBX / iTunes / ADB / FFS-zip cards).
2. **Logical paths** — container children carry device / logical paths in `member`, so the plumbing's
   `logical_path` (vpath without `evN:`) already reads `/ffs.clbx!/private/var/mobile/...`,
   `/Backup/Manifest.plist!/AppDomain-…/Documents/ChatStorage.sqlite`, `/x.ab!/apps/<pkg>/db/x.db`. Child meta adds
   `ios_domain` / `ios_relative_path` (iTunes) and `android_device_path` (ADB: `/data/data/<pkg>/databases/x.db`); a
   decoder that wants the on-device path of an ADB member can read it from there if the plumbing passes item meta.
3. **Folder-form iTunes backups** — the folder scan also ingests the hashed originals. Optional improvement: when a
   folder contains `Manifest.plist` + `Manifest.db`/`.mbdb`, the scan could mark the `xx/<40 hex>` files as
   "listed-only" (hash, no content analysis) so decoders do not run twice on unencrypted backups.

## Formats that must be exported first (vendor export steps)

`analyser/ingest/logical/vendor_guide.py` names these files and shows the steps. In every case: **record the vendor
tool name and version, the export settings, and the SHA-256 of every exported file for the Bharatiya Sakshya
Adhiniyam 2023 s.63 certificate**, and keep the original vendor file unchanged beside the export.

| Format | How it is recognised | What to do |
|---|---|---|
| MSAB XRY `.xry` / `.xrycase` / `.xrep` | extension; `XRY` + section header in content (signature unverified) | XAMN → File tree → Export files with **"Reflect original path"** → add the folder. Physical: export the binary image (raw `.bin`) and add it as a disk image. Parsed records: XAMN / XEC Export XML or Excel. |
| Oxygen `.ofbr` (report backup) | extension (`.ofb`/`.ofbx` are read by the Oxygen importer) | Ask for the source extraction, or export its file system to ZIP/TAR in Oxygen Forensic Detective. |
| Magnet AXIOM `Case.mfdb`, portable case folder | name / extension (+ SQLite header) | Ingest the original evidence the case was built from; for parsed records use AXIOM's XML/CSV export. The `.mfdb` itself is still indexed as a SQLite database. |
| MOBILedit `.mobiledit` package, `mobiledit_backup.xml` backup | extension / file name | MOBILedit Forensic → Export → **CLBX** (file system) or **UFDR** (both read natively). |
| Samsung Smart Switch (`.spbm`, `.bk` in a Smart Switch folder, PC backup folder) | extension / folder name (unverified) | Import with the backup password in Oxygen (13.2+) or MOBILedit, export file system or UFDR. |
| Oppo / Realme / OnePlus Clone Phone, Vivo EasyShare | folder names (`com.coloros.backuprestore`, `com.oplus.backuprestore`, `com.vivo.easyshare`; unverified) | Obtain a full file system or UFDR of the handset from a forensic tool. |

Background and sources: `docs/research/vendor-mobile-formats.md`; validation status: `docs/validation/vendor-formats.md`.
