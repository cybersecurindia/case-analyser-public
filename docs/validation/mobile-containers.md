# Mobile extraction containers: CLBX, UFD / UFDX, iTunes / Finder backups, ADB backups, file-system dumps

Scope: getting the files of a phone extraction into the case under their ORIGINAL device paths and times, with
the extraction's own metadata, so that the app decoders (`analyser/extract/parsers/mobile`, see `mobile-ios.md`,
`mobile-plumbing.md`) and the Devices view (`mobile-devices-ui.md`) can work on them. Code:
`analyser/ingest/logical/{clbx,ufd,itunes_backup,adb_backup,mobile_detect}.py`, dispatched from
`analyser/ingest/containers.py` (`expand()`), recognised in `analyser/extract/sniff.py`. Overview: `docs/MOBILE.md`.

Tests: `tests/test_mobile_containers.py` (35 tests) with the generators in
`tests/test_mobile_containers_fixtures.py`. **Every input is synthetic**, built from the published layouts with
fictional values (test IMEIs, `+9198000000xx` numbers). Nothing here has been run on a real extraction yet; see
"Needs real-device validation" for each format.

## What the examiner gets

| Format | Recognised by (content first) | Members enter the case as | Times | Container meta | Device record |
|---|---|---|---|---|---|
| **CLBX** (Cellebrite full file system) | ZIP whose root `version` member starts with `CLBX-` and that has `metadata*/metadata.msgpack` (any file name) | `mount_point` + path: `private/var/mobile/Library/SMS/sms.db`, `System/Library/...` | from `metadata.msgpack` (ns precision): mtime, atime, birth → ctime column; inode change time, mode, uid/gid, inode, iOS protection class → child meta (`clbx_zip_path` keeps the ZIP name) | `meta.clbx`: version, file systems + mount points, counts, records without content (BFU/AFU; `metadata_only` + sample), symlinks (+ targets), damaged-metadata errors | platform detection on the tree + a `.ufd` under `extra/` (model, IMEI, tool, version, extraction type) |
| **UFD** (`.ufd`, INI) | text starting with a section header + `[Dumps]` or `UfdVer=` (UTF-8 / UTF-16, any name) | see "UFD rules" below | – | `meta.ufd`: every value **as written** (`values`, "Section / Key"), device, extraction, dumps with resolution status and hash check, HMAC (recorded, not re-computable) | only when no named dump file is present in the evidence folder (else the dump ZIP carries it) |
| **UFDX** (`.ufdx`, XML `EvidenceCollection`) | `<EvidenceCollection` + `<Extraction` | each listed `.ufd` is an item of the evidence itself; extractions outside the folder are expanded under `<extraction folder>/` | – | `meta.ufdx`: attributes, DeviceInfo, extraction list with status | only when none of its extractions is in the evidence folder |
| **ZIP beside a .ufd** | a `.ufd` in the same folder names this ZIP in `[Dumps]` | members of a file-system dump folder (`ZIPLogicalPath`, e.g. `Dump/`) re-rooted to device paths (`data/data/...`); key-store / `extra` folders keep their ZIP path; `meta.zip_path` + `meta.ufd_dump` per member | ZIP entry times | `meta.ufd` (descriptor, dumps, roots, members re-rooted) | detection + UFD device / tool / extraction values merged |
| **iTunes / Finder backup, folder** | `Manifest.plist` with `BackupKeyBag` / `Lockdown` keys | `<Domain>/<relativePath>` (`AppDomain-net.whatsapp.WhatsApp/Documents/ChatStorage.sqlite`) under the Manifest.plist item | catalogue: LastModified → mtime, Birth → ctime; status-change time, mode, uid/gid, inode, protection class, file id → child meta | `meta.itunes_backup`: catalogue type, counts, folders, symlinks, listed-but-absent files, encryption result | Info.plist + Manifest.plist Lockdown + Status.plist |
| **iTunes / Finder backup, ZIP** | ZIP holding a folder with `Manifest.plist` + `Manifest.db` / `.mbdb` | `<backup folder in ZIP>/<Domain>/<relativePath>`; descriptors and anything uncatalogued keep their ZIP path | as above | as above, one entry per backup folder | as above |
| **ADB backup** (`.ab`) | `ANDROID BACKUP\n` | tar paths `apps/<pkg>/<token>/...`; `meta.android_device_path` (`/data/data/<pkg>/databases/x.db` ...) + `android_package` | tar mtime | `meta.adb_backup`: version, compression, encryption, rounds, packages | platform android + packages (the format holds no model / IMEI) |
| **Full-file-system ZIP / TAR** (GrayKey, Elcomsoft, UFED FileDump, TWRP / adb tars) | ordinary ZIP / TAR + platform signals (below) | paths as stored | as stored | `meta.mobile_device` incl. `fs_root` (prefix of the device root inside the archive) and `value_sources` (which member each value came from) | yes |

Every device record is ONE `device.info` artifact per container (category Data File; locator
`<clbx|ufd|ufdx|itunes|adb|fs>:<platform>:device`, deliberately NOT `mobile:` so it is not counted as an app) with the
field names `analyser/features/devices.py` reads: platform, make, model, product_type, device_name, os, os_version,
build, serial, imei[], phone_numbers[], iccid[], udid, time_zone, extraction_type, tool, tool_version, container,
container_version, extraction_start (epoch where the source has a real timestamp; UFD dates stay as written),
encrypted. The same values are always stored on the container item as `meta.mobile_device`.

**Plumbing still needed (not owned here):** `analyser/ingest/worker.py` must forward `sink.artifacts` into
`res["an"]["artifacts"]` (see `docs/MOBILE.md`). Until then the device records exist only as `meta.mobile_device`.
The hook was exercised in a local simulation (all four container types produced their card in
`/api/cases/{c}/devices/summary`).

## UFD rules (nothing read twice, nothing silently lost)

* A descriptor that is an evidence file: each `[Dumps]` file is resolved beside it (relative, Windows separators,
  case-insensitive per path component).
  * **missing** → placeholder child (status `error`, "... not found beside the descriptor: <name>"), container status
    `error` listing the missing files; never a crash.
  * **inside the descriptor's folder tree** → that file is part of the same evidence folder and is processed as its own
    item (where the ZIP re-roots its dump folders). The descriptor only records it and re-computes the recorded
    SHA-256 / MD5 / SHA-1 (`hash_check` match / mismatch / not_stored). A mismatch makes the descriptor a problem item
    ("Stored hash mismatch", bucket `corrupt:hash_mismatch`).
  * **outside that tree** (`..\other\x.zip`) → it would otherwise not be in the case, so it is expanded here under
    `<dump key>/...` (CLBX / ZIP / TAR by content; a physical `.bin` image is recorded as "not expanded - add it as
    disk-image evidence").
* A descriptor inside another container (UFDR, CLBX `extra/`, ZIP): **metadata only**, no device record (the outer
  container carries or detects its own).
* Dates (`Date=28/07/2024 07:27:27 (-4)`) are kept exactly as written; the day/month order is not guessed.

## Encrypted backups

| | iTunes / Finder (iOS 10.2+ and older) | ADB (`AES-256`) |
|---|---|---|
| Passwords tried | the evidence's password list (`opts["passwords"]`, the same list ZIP / Office / Signal use), in order | same |
| Key derivation | DPSL/DPIC present: PBKDF2-HMAC-SHA256(password, DPSL, DPIC) → PBKDF2-HMAC-SHA1(…, SALT, ITER) → 32-byte passcode key; older keybags: SHA1 step only | PBKDF2-HMAC-SHA1(password, user salt, rounds, 32); version 1: low 8 bits of each character, version ≥ 2: UTF-8 |
| Verification | RFC 3394 AES key unwrap of a passcode-wrapped class key (integrity check fails for a wrong password) and of `ManifestKey` | master-key blob unpadding + master-key checksum: PBKDF2 over the master key as a Java `char[]` made by **sign extension** (bytes ≥ 0x80 → U+FF80..U+FFFF, UTF-8 encoded) — the AOSP quirk; the plain-bytes form is also accepted |
| Content | `Manifest.db`: AES-256-CBC zero IV with the unwrapped ManifestKey. Each file: its `EncryptionKey` (4-byte class + RFC 3394 wrapped key; the record's ProtectionClass decides the class key), AES-256-CBC zero IV, streamed, truncated to the recorded `Size`. Legacy `Manifest.mbdb`: the record's key field, same scheme | AES-256-CBC (master key, IV) → zlib → tar, streamed |
| No working password | container status `encrypted`: "password required" (no passwords) / "none of the supplied passwords worked" (bucket `encrypted:wrong_password`); device info from Info.plist / Manifest.plist Lockdown is still recorded (they are not encrypted); a zipped backup keeps its raw members (noted "encrypted backup content (not decrypted)") | status `encrypted` with the same wording; header recorded |
| Library | `cryptography` only (AES, key unwrap); PBKDF2 via `hashlib` | same |

Cost: a real iOS 10.2+ keybag uses DPIC ≈ 10,000,000 SHA-256 rounds — about 3–5 s per password tried; put the right
password first in the list.

## Platform detection (file-system dumps)

| Signal | Strength | Values |
|---|---|---|
| `build.prop` (`system/`, `system/system/`, `vendor/`, `product/`, `odm/`, root) with `ro.build.*` / `ro.product.*` | strong (Android) | make, brand, model, device, os_version, sdk, build, fingerprint, security patch, serial (`ro.serialno`, rare), build date |
| `data/system/packages.xml` (text XML; Android 12+ binary ABX: package ids from code paths) + `data/data/<pkg>/…` tree | medium + tree | installed package count |
| `data/property/persistent_properties` | value | time zone |
| `System/Library/CoreServices/SystemVersion.plist` / `installd/…/LastBuildInfo.plist` with ProductName iPhone OS / iOS / iPadOS | strong (iOS) | os, os_version, build (macOS SystemVersion is ignored) |
| `root/Library/Lockdown/data_ark.plist`, `wireless/Library/Preferences/com.apple.commcenter*.plist` + `private/var/mobile` tree | medium + tree | device name, time zone, IMEI(s), MEID, phone number, ICCID |

A record needs a strong signal plus the user-data tree (or a medium signal), or a medium signal plus the tree, so
a ROM / OTA zip (build.prop, no `/data`) or a Mac's SystemVersion.plist does not become a phone. Detection runs after every ZIP / TAR expansion,
also when the expansion stopped at `max_members` (a phone file system usually exceeds the default 100,000):
the marker files are then read straight from the archive (CLBX: also the `.ufd` under `extra/`).

## Known limits

* **Folder-form iTunes backups are ingested twice in shape**: the evidence folder scan adds the hashed originals
  (`ab/abcdef…`, encrypted bytes for encrypted backups) and Manifest.plist adds the logical tree (decrypted). App
  decoders therefore can see an unencrypted backup's databases twice (hashed name and logical name; the same
  SHA-256, so they are exact duplicates in the case). See `docs/MOBILE.md` for the proposed plumbing fix.
* Folders and symbolic links of CLBX / iTunes catalogues are counted (and sampled in meta), not emitted as items, so a
  phone's folder count does not consume `max_members`. CLBX records listed without content (BFU) are counted and
  sampled (200), not emitted as placeholders.
* `max_members` (default 100,000) is usually too small for a full file system (500 k – 2 M files): raise it for
  mobile evidence. The container then shows status `limit`, the device record is still produced.
* CLBX `metadata.msgpack` is decoded by a small pure-Python streaming reader (no msgpack dependency); about 1–2 µs
  per value — a 1 M-file extraction needs tens of seconds and a few hundred MB for the per-path records.
* An encrypted `Manifest.db` is decrypted in memory (typically < 100 MB).
* ADB backups carry no device model / IMEI; the record says platform android + packages only. Key/value (`k/`)
  backup data is kept as stored (binary BackupDataOutput format, not decoded).
* A `.ufd` HMAC (`[Hash] HMAC=`) is keyed with Cellebrite's key: recorded, never verified.
* UFD dumps of type other than `ZIPfolder` inside the evidence folder are processed as whatever the file is (a raw
  physical `.bin` is not a container here; add it as disk-image evidence).

## Needs real-device validation

* **CLBX**: real CLBX 0.3.x files from UFED / Inseyets (iOS and Android), especially: multiple file systems,
  non-UTF-8 path keys (the reader falls back to Latin-1, as reported by iLEAPP on real files), INT64_MAX times
  (treated as "no time"), very large metadata.msgpack (memory / time), `extra/` content naming.
* **UFD / UFDX**: real UFED 7.x / Inseyets descriptors (key names in `[General]` / `[DeviceInfo]` differ between
  versions and device families; only the keys listed in `ufd.ufd_summary` are mapped, every value is kept in
  `values` regardless), UTF-16 files, `[SHA256]` keyed by file name vs dump key, UFDX with extractions in sibling
  folders.
* **iTunes / Finder**: real encrypted backups from iOS 12–18 (Finder and iTunes for Windows), very large Manifest.db,
  iOS 9 `Manifest.mbdb` backups (plain and encrypted), backups with `Manifest.db-wal`.
* **ADB**: real `adb backup` files of Android 4.x – 12 (versions 1–5), compressed and encrypted, including passwords
  with non-ASCII characters (checksum quirk), truncated transfers.
* **File-system dumps**: GrayKey, Elcomsoft iOS Forensic Toolkit (tar), Magnet Acquire, UFED FileDump zips (prefix
  folders), Android 12+ ABX `packages.xml` (package count is approximated from code paths).

## Format references (read, not copied)

* CLBX: public specification README, github.com/cellebrite-labs/clbx (version 0.3.0).
* UFD / UFDX: published descriptions of UFED output and the Apache-2.0 reader crush-forensics (`crush/core/ufd.py`,
  `ios_keybag.py`) by Marco Neumann; iLEAPP (MIT) notes on CLBX time fields. No code copied.
* iOS backup keybag / encryption: the documented scheme (iphone-dataprotection research, Apple Platform Security
  guide) implemented from the description with `cryptography`.
* ADB backup: AOSP BackupManagerService behaviour as documented publicly (header lines, PBKDF2 parameters, master-key
  blob layout and checksum).
