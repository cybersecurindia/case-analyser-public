# Oxygen Forensic backups (.ofb / .ofbx / .ofbr)

**Status:** reverse-engineered from public descriptions. **No real Oxygen backup has been examined.** Tested on
synthetic OFB-like ZIPs only. Results must be checked against Oxygen's own extraction report until real backups have
been validated (see "Samples needed").

Code: `analyser/ingest/logical/oxygen.py` (expander, probe, detection helpers),
`analyser/features/oxygen_images.py` (physical-image action), dispatch in `analyser/ingest/containers.py`
(`oxygen_backup`), detection in `analyser/extract/sniff.py` (kind `ofb`). Tests: `tests/test_oxygen_backup.py`.

## Public sources

| Source | What it says |
|---|---|
| Magnet Forensics blog, "Loading Oxygen images into AXIOM" (https://magnetforensics.com/blog/loading-oxygen-images-axiom) | OFB files are ZIP-compatible: rename to .zip and browse. A physical extraction holds a single raw/binary image file that can be extracted and loaded in other tools. For iOS, Oxygen stores the files an iTunes backup would contain "within the .OFB in their own format", so some databases are harder to read. |
| FileInfo, .OFBX (https://fileinfo.com/extension/ofbx) | Oxygen Forensic Detective backup, used to share data with other Detective users; opens in the free Oxygen Forensic Viewer. |
| FileInfo, .OFB / .OFBR (https://fileinfo.com/extension/ofb, https://fileinfo.com/extension/ofbr) | .ofb: Oxygen Forensic (Extractor) backup. .ofbr: "important data" backup. |
| Forensic Focus, Oxygen Forensic Detective 17.3 release note | OFBR exports can be selective (sections, applications, time ranges). |
| Elcomsoft blog, "iOS Backups: Leftover Passwords" (2022) | Oxygen sets a temporary iTunes-backup password while acquiring (reported as 123456, older versions "oxygen"). This concerns the device-side iTunes backup, not the OFB file. It is NOT tried automatically; an examiner may add it to the case password list. |

Searches of GitHub, DFIR blogs and forums (December 2026) found no public specification, parser, member list,
manifest description or schema of Oxygen's parsed-data databases. No GPL code was read or used.
The Magnet page could not be fetched from the build environment; its content is quoted from search-result summaries
and the brief and should be re-read by the validator.

## What it does

### Detection (content first)

* A ZIP is an Oxygen backup when its extension is `.ofb` / `.ofbx` / `.ofbr`, or (renamed file) a member path
  names "Oxygen Forensic / Extractor / Detective / Software", or a small root `.xml/.json/.ini/.info` file contains
  that text. The Oxygen check runs before the iTunes-ZIP check, so an OFB holding an iTunes-style backup keeps its
  Oxygen context.
* Not a ZIP, with an Oxygen extension and binary content: kind `ofb`; the expander identifies the bytes
  (`identify_blob`: SQLite, 7z, RAR, GZIP, plist, XML, Firebird, raw disk image, else entropy). Near-random content
  (>= 7.9 bits/byte) is reported as status **encrypted** with the note "export from Oxygen without password or as a
  file-system ZIP/UFDR". Proprietary encryption is never attacked.
* A SQLite file named `.ofb` stays a SQLite item (flagged extension mismatch) so the normal database handling and
  App Finder see it.

Sniff kind: **`ofb`** (aliases `ofbx`, `ofbr`), container kind **`oxygen_backup`**, MIME
`application/x-oxygen-forensic-backup`. File picker filter: `*.ofb;*.ofbx;*.ofbr`.

### Expansion

1. **Wrapper folder**: when all members share one top folder that is not a device folder or backup domain, it is
   dropped from mapped paths.
2. **Mapping rules** (child `meta.oxygen_mapping`, original member in `meta.oxygen_zip_path`):
   * `itunes-backup` - a folder with `Manifest.plist` + `Manifest.db`/`Manifest.mbdb` is read by the iTunes backup
     reader: `<Domain>/<relativePath>` with catalogue times.
   * `ios-domain` - top folders named like iOS backup domains (`HomeDomain`, `MediaDomain`, `CameraRollDomain`,
     `WirelessDomain`, `KeychainDomain`, `AppDomain-<bundle>`, `AppDomainGroup-<group>`, `AppDomainPlugin-<id>`,
     `SysContainerDomain-*`, ...): kept as `<Domain>/<relativePath>` with `meta.ios_domain` and
     `meta.ios_relative_path`. **Assumption**: that "Oxygen's own format" for iOS is a domain-folder layout. If real
     backups use hashed names without a catalogue, files keep their ZIP paths (rule `zip-path`) and only content-based
     parsers will find them.
   * `device-fs` - the folder that holds a device root (`data/data/`, `data/user/N/`, `system/build.prop`,
     `system/app/`, `private/var/mobile/`, `System/Library/CoreServices/`) is found and members are re-rooted to the
     device path (`data/data/com.whatsapp/databases/msgstore.db`). Siblings such as `sdcard/`, `vendor/` under the
     same root are re-rooted too.
   * `zip-path` - everything else keeps its ZIP path.
3. **Oxygen's own databases**: SQLite files outside the device tree get `meta.oxygen_note` and no `meta.parser`;
   App Finder therefore includes them and may propose candidate chats / calls / contacts (heuristic, examiner
   accepts). Their count is `meta.oxygen.databases_unclaimed`.
4. **Physical images**: a member whose first 8 KiB carry a GPT, MBR, boot-sector, ext4, F2FS, APFS, HFS+ or Android
   sparse signature, or a `.bin/.img/.dd/.raw/.001/.image/.dump` member of >= 16 MiB, is flagged
   `meta.oxygen_physical_image` (signature, size, ZIP path, action `add_as_disk_image`). Android boot images are not
   flagged. Disk images are not opened automatically inside a container; the examiner action below adds one.
5. **Device record**: one `device.info` artifact (`container = "oxygen_backup"`, same field names as other
   containers: platform, make, model, os, os_version, serial, imei[], phone_numbers[], iccid[], tool, tool_version,
   extraction_type, extraction_start ...). Precedence: iTunes plists > device files (build.prop,
   SystemVersion.plist, commcenter plists via `mobile_detect`) > descriptor files. Descriptor harvesting reads small
   root-level XML / JSON / INI / plist / text files (<= 1 MiB, <= 2 folders deep) and maps keys such as Model,
   Manufacturer, IMEI, SerialNumber, OSVersion, ExtractionType, ExtractionDate, SoftwareVersion / OxygenVersion.
   The file each value came from is in `meta.oxygen.descriptor_sources`. This is **heuristic** - real descriptor
   names and keys are unknown.
6. **Standard ZIP encryption**: ZipCrypto through Python's `zipfile`; WinZip AES (AE-1/AE-2, 128/192/256-bit) by a
   reader written from the published WinZip AES specification (PBKDF2-HMAC-SHA1 1000 iterations, AES-CTR
   little-endian counter, HMAC-SHA1 10-byte authentication code; `cryptography` package, already a dependency).
   Passwords come from the case password list. A failed authentication code marks the child
   `meta.integrity_warning`. If no password opens the members, the container status is `encrypted` with the note
   above. Members are placeholders with status `encrypted`.

`meta.oxygen` on the container: format version string, label, wrapper, layouts found, counts per mapping rule,
encryption statistics, physical images, descriptor sources, and the "reverse-engineered" note.

### Evidence wizard

`probe(path, passwords)` (called by `analyser/ingest/file_evidence.py`) returns label, layout list, platform,
device / extraction fields from descriptors, `encrypted`, `password_needed`, `password_ok` and a message. It reads
member names and small descriptor files only.

### Physical image action

`GET /api/cases/{c}/oxygen/physical-images` lists flagged members.
`POST /api/cases/{c}/oxygen/physical-images/{item}/extract` (`{add_as_image?: true, label?, custodian?, options?}`)
copies the image to `<case>/exports/oxygen_physical_images/item<id>-<name>` from the case store, or (not stored)
from the Oxygen backup on disk (decrypting standard ZIP encryption with the evidence's passwords). SHA-256 and MD5
are computed; when the case holds the item's SHA-256 a mismatch aborts and deletes the copy. Audit:
`oxygen.physical_image.extract`; with `add_as_image` the copy is registered through the normal disk-image route
(`evidence.add`). Blocked in the reader edition. Copying is synchronous. An Android **sparse** image must be
converted (`simg2img`) before it can be added.

## Limits

* Layout, descriptor names, extraction metadata and the iOS storage format are unknown; mapping rules are guesses
  that degrade to "keep the ZIP path".
* No file-system metadata (owner, mode, inode, original timestamps) is known to exist in OFB; child times are ZIP
  entry times (local time without zone, stored as UTC by convention) unless the iTunes catalogue supplies them.
* Oxygen's parsed-data databases are not decoded by a dedicated parser; App Finder candidates are investigative aids.
* Non-ZIP backups (other container versions, proprietary encryption) are identified and reported, not read.
* Physical images are not expanded inside the container; one deliberate action per image.
* 7z / RAR content with an Oxygen extension is named but not expanded through the Oxygen path.

## Samples needed (from test devices only)

1. Android logical / file-system OFB (Extractor) and the same extraction as OFBX (Detective export) and OFBR.
2. Android physical OFB (single raw image inside) - also a sparse-image case if Oxygen produces one.
3. iOS logical (iTunes-style) OFB, with and without an iTunes backup password.
4. iOS full-file-system OFB (checkm8 / agent) if available.
5. A password-protected OFB/OFBX export (to learn whether it is standard ZIP encryption).
6. Oxygen's extraction report (PDF/XLSX) for each, to compare device fields, file counts and hashes.

For each sample record: member listing (`unzip -l` / `7z l -slt`), root descriptor files, folder naming, where the
device files live, the extraction type label Oxygen shows, and the SHA-256 of a few known files in both tools.
