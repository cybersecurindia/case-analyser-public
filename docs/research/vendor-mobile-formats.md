# Vendor mobile extraction formats: research note

Status: research only (December 2026). No product code was changed for this note.
Scope: phone extractions that reach Case Analyser in formats other than the ones it already reads (UFDR, CLBX, UFD/UFDX,
iTunes/Finder backups, ADB `.ab`, full-file-system `.zip`/`.tar`; see `docs/MOBILE.md`).

## How this was researched, and how far to trust it

- Sources are public: vendor documentation and blogs, forensic forums, DFIR papers, and open-source code. Every claim
  below has a source link. Where a claim comes from one community source, or from a summary rather than the primary
  page, it is marked **(unverified)**.
- The research session could reach GitHub and a web search tool, but **not** the vendor sites directly
  (msab.com, oxygenforensics.com, magnetforensics.com, belkasoft.com, elcomsoft.com, sleuthkit.org and forensicfocus.com
  were blocked). Statements attributed to those sites come from search-result summaries of their pages. Re-check them
  before you rely on them for a court-facing claim.
- **No vendor sample files were available.** Each "parse natively" recommendation below starts with "get two or three
  real samples and check the magic bytes". Nothing here was tested against a real file.
- GPL code (for example `libdar`) was treated as a source of format knowledge only. MIT and Apache-2.0 code may be
  reused with attribution in `docs/THIRD_PARTY.md`.

## Summary table

Feasibility: **High** = documented or simple container, no vendor secret needed. **Medium** = reverse-engineered by
others, or needs the user's password. **Low** = proprietary and encrypted with vendor keys. **Unknown** = no public
information; needs a sample.

Recommendation: **(a)** parse natively, **(b)** ask the user to export from the vendor tool to a supported format,
**(c)** not feasible.

Effort: S = up to 2 days, M = 3 to 7 days, L = more than 2 weeks or open-ended. Estimates assume the existing
ZIP/TAR/ADB/iTunes ingest code is reused, and they exclude getting samples.

| Format | Vendor | Structure | Encrypted? | Public docs / readers | Feasibility | Recommendation | Effort |
|---|---|---|---|---|---|---|---|
| `.ofb` (legacy backup) | Oxygen Forensics | ZIP archive. Holds the acquired image (`.bin`) or file-system files, plus Oxygen data | Not by default. A ZIP password is possible **(unverified)** | None official. Magnet and a forum thread say "rename to .zip" | High | **(a)** sniff as ZIP, then reuse the FFS / raw-image logic | S |
| `.ofbx` (current backup) | Oxygen Forensics | Undocumented. Stores a hash for integrity checks | Optional user password (v18.1+) | None | Unknown | Probe a sample first. If it is ZIP or SQLite, use **(a)**. Otherwise use **(b)**: Detective's "export file system to archive" (tar/zip), or the raw image | probe 0.5d, then S or (b) |
| `.ofbr` (report backup) | Oxygen Forensics | Subset of `.ofbx` (items marked "important" only) | As `.ofbx` | None | Low | **(b)** export the source extraction instead | n/a |
| `.xry` / `.xrycase` | MSAB XRY / XAMN | Proprietary section container (`SEC/MET`, `SEC/DAT`, `SEC/MAP`, `SEC/HSH`, ...) **(unverified)** | Yes. Segment data is encrypted, with an optional 256-bit encryption mode | None official. `xry-extract` (MIT) calls MSAB's own DLLs | Low | **(c)** natively. **(b)** XAMN file-system export with "Reflect original path" (+ raw `.bin` for physical), and XAMN XML/Excel for parsed records | n/a |
| XRY text report folder (XAMN/XRY "report" export) | MSAB | Folder of per-category UTF-16 text reports | No | Autopsy's XRY Data Source Processor (Apache-2.0) | Medium | Optional **(a)** for parsed records only (no files) | M |
| AXIOM `Case.mfdb` / portable case | Magnet Forensics | Case database (reportedly SQLite **(unverified)**) + attachments + bundled viewer | Not known to be | None for the schema. The schema changes with AXIOM versions | Medium (technical), Low (maintenance) | **(b)** ingest the original images the case was built from. For parsed data use AXIOM XML/CSV export | L if native |
| Magnet ACQUIRE output | Magnet Forensics | Android "quick": ZIP with `adb-data.tar`, `sdcard/`, `Agent Data/*.db`, `image_info.txt`, `activity_log.txt`. iOS: iTunes-style backup. Full: `.zip`/`.tar`. Physical: `.bin`/`.dd` | Only if the iTunes backup is encrypted | Blog/book descriptions | High | **(a)** recognise `image_info.txt`, treat `adb-data.tar` as the ADB tar stream, read the agent DBs | S |
| GrayKey output | Magnet (Grayshift) | `files_full.zip` (FFS), `keychain.plist`, `mem.zip`, `passwords.txt`, PDF report | No (the keychain is already decrypted into the plist) | Magnet blogs. iLEAPP reads the zip | High | **(a)** already ingests the FFS zip. Add a `keychain.plist` reader and device info | S |
| EIFT output | Elcomsoft | `data.tar` / `system.tar` (FFS), `keychain.xml` | No | Elcomsoft blog | High | **(a)** tar is supported. Add a `keychain.xml` reader | S |
| EPB / Phone Viewer iCloud output | Elcomsoft | iCloud backups are written in iTunes backup format. iCloud sync data uses Elcomsoft's own formats | iTunes encryption only | Elcomsoft docs | High (backups) / Unknown (sync data) | **(a)** for backups (already supported). **(b)** for the rest | 0 |
| Belkasoft acquisitions | Belkasoft | iOS: `.tar` (includes keychain). Android: agent backups, `.dar` (Disk ARchive) | No | DAR: `libdar` (GPL, read-only reference) | High (tar) / Medium (DAR) | **(a)** tar now. DAR later, if users actually receive it | 0 / M |
| Belkasoft case (`.bec`/`.belk*`) | Belkasoft | Not found. The extension could not be confirmed | Unknown | None | Unknown | **(b)** use the source images | n/a |
| MOBILedit backup (`mobiledit_backup.xml` + files folder, `.mobiledit` package) | Compelson | XML + a folder of phone files. The package is optionally encrypted | Optional | Vendor manual. The **export** XML has a published spec | Medium | **(b)** MOBILedit exports **UFDR and CLBX**, which are already supported. Optional **(a)**: documented `mobiledit_export.xml` | 0 / M |
| HiSuite / KoBackup | Huawei | Folder: `info.xml`, `*.db` (contact, sms, ...), `<pkg>.tar[.N]`, `<pkg>.apk`, media | Yes, with the user's password. PBKDF2-SHA256 → AES-GCM unwraps a per-backup key; files are AES-CTR; split parts are AES-GCM | `kobackupdec` (MIT), Belkasoft and Habr write-ups | Medium | **(a)** with the case password list. Port the logic from `kobackupdec` (MIT) | M |
| MIUI backup `.bak` | Xiaomi | Per-app `.bak` = MIUI text header followed by a standard `ANDROID BACKUP` stream **(partly unverified)** | Usually not **(unverified)** | John the Ripper's `androidbackup2john.py` skips the header ("untested hack") | High | **(a)** extend `adb_backup.py` to skip the leading header lines | S |
| Smart Switch (mobile `.bk`, PC/Mac backup folder) | Samsung | Per-category compressed and encrypted files. The layout changes between versions | Yes. AES-256-CBC. Older versions used fixed key/IV; some versions use PBKDF2 of the user PIN; PC ≥ 4.2.20113.5 changed the method | Peer-reviewed papers (FSI:DI 2018/2020/2021). No vetted open-source tool | Medium-Low | **(b)** for now (Oxygen/MOBILedit import with the password, then export FFS/UFDR). **(a)** is a research project needing samples | L |
| Clone Phone / ColorOS backup, EasyShare | Oppo / Realme / Vivo | Undocumented | Unknown | None found | Unknown | **(c)** for now. Ask for an FFS/UFDR from a forensic tool | n/a |
| Android FFS `.tar`/`.zip`/`.tar.gz` (any tool) | various | Standard archives | No | ALEAPP (MIT) | High | Already **(a)**. Check that `.tar.gz`, `.tar.xz` and split `.tar.0/.1` work | S |

## Format notes

### Oxygen Forensic Detective (`.ofb`, `.ofbx`, `.ofbr`)

- **`.ofb`** is the older Oxygen backup. Magnet's blog says OFB files "are compressed archives that can be renamed to
  ZIP", and the raw `.bin` inside can then be loaded into AXIOM. A Forensic Focus user reports the same, and notes that
  the contents depend on the extraction type (physical image versus file-system files).
  Sources: <https://www.magnetforensics.com/blog/loading-oxygen-images-axiom/>,
  <https://www.forensicfocus.com/forums/general/open-oxygen-ofb-file-in-cellebrite/>, <https://fileinfo.com/extension/ofb>.
  Belkasoft X also lists "OFB images" as an input (<https://belkasoft.com/x_mobile>).
- **`.ofbx`** is the current full-extraction format. Oxygen's v18.1 notes add an optional user password and an
  integrity check. Hash calculation was added earlier. Detective 13.1 can put the free Oxygen Forensic Viewer in the
  same folder. The CLI in v18.1 can save extractions as `.ofbx`/`.ofbr`.
  Sources: <https://www.forensicfocus.com/news/whats-new-in-oxygen-forensic-detective-v18-1/>,
  <https://www.oxygenforensics.com/news/oxygen-forensic-detective-v-18-updates/>, <https://fileinfo.com/extension/ofbx>,
  <https://oxygenforensics.com/uploads/doc_guide/Oxygen_Forensic_Viewer.pdf>.
  **No public description of the container was found.**
- **What maps to the device file system:** for file-system extractions, the device tree. For physical extractions, a
  raw image that the disk-image path already handles. Oxygen's own parsed data is **vendor-parsed** and should not be
  reverse-engineered. Case Analyser's own decoders should run on the device files.
- **Export route (b):** Oxygen exports reports as XLS/XLSX/PDF/XML. For decrypted Android extractions, Detective can
  export the decrypted file system to an archive "for import into other tools".
  Source: <https://oxygenforensics.com/en/data-export-in-ofd/> (via search summary).
- **Recommendation:** add `.ofb` as a ZIP-family container now; that is cheap. For `.ofbx`, get a sample and check
  the first bytes (`PK\x03\x04`, `SQLite format 3\0`, or something else) before committing to anything. If it is
  password-protected with vendor-specific crypto, use route (b).

### MSAB XRY / XAMN (`.xry`, `.xrycase`, `.xrep`, report exports)

- The `.xry` file is a proprietary container. MSAB describes it as a "secure container" that can be written with
  256-bit encryption, and as "locked down and audited for reads".
  Sources: <https://newsroom.msab.com/about-us/our-company/newsroom/press-releases/2022/xry-the-msab-extraction-solution-comes-with-new-features-centered-on-ensuring-the-chain-of-custody-of-digital-evidence/>,
  <https://www.msab.com/wp-content/uploads/2022/05/XRY_Physical_EN.pdf>.
- The community project **xry-extract** (MIT, 2026) describes the layout as an `XRY` container of sections
  (`SEC/MET`, `SEC/DAT`, `SEC/MAP`, `SEC/DID`, `SEC/HSH`) made of `SEG`…`seg` segments with 16-byte tags. It states
  that the segment data is encrypted (entropy ≈ 8 bits/byte), so a structure parser alone cannot read it. The tool
  works only by loading `XryCore.dll`/`XryCoreClr.dll` taken from the user's own XAMN Viewer. It does **not** support
  `.xrycase`. Source: <https://github.com/napiorkowsky/xry-extract>.
  **Do not ship or call MSAB DLLs.** Their use is governed by MSAB's licence, and doing so would tie Case Analyser to
  Windows and .NET.
- **Export route (b):** XAMN Viewer/Spotlight → File tree → export with **"Reflect original path"**, which gives a
  folder Case Analyser already ingests. For physical extractions, export the binary image from XAMN Elements
  ("Examine in hex"). XEC Export batch-exports to PDF/Excel/HTML/Nuix and other formats.
  Sources: <https://www.forensicfocus.com/forums/general/xry-format-explore-the-filesystem/>,
  <https://www.msab.com/blog/how-to-export-binary-data/>, <https://www.msab.com/product/manage/xec-export/>.
- **XRY text reports:** Autopsy (Apache-2.0) has an "XRY Report Data Source Processor". It reads a folder of XRY
  report files and picks a parser by report type (calls, messages, contacts, device info, web bookmarks). This can
  serve as format documentation if users often receive XRY reports rather than `.xry` files. These reports contain
  parsed records, not the device file system.
  Sources: <https://sleuthkit.org/autopsy/docs/api-docs/4.19.0/_x_r_y_data_source_processor_8java_source.html>,
  <https://www.sleuthkit.org/autopsy/docs/api-docs/4.22.1/_x_r_y_report_processor_8java_source.html>.
- **Recommendation:** (c) for native `.xry`; (b) with a short "how to export from XAMN" guide in `docs/MOBILE.md`. The
  UI should recognise `.xry`/`.xrycase` and show that guidance rather than a generic "unsupported file" message.

### Magnet AXIOM (`.mfdb`, portable case) and Magnet ACQUIRE

- An AXIOM case is `Case.mfdb` plus a folder of attachments. A portable case bundles the case data, an AXIOM Examine
  executable and its dependencies, runs on Windows only, and must be shared as a whole folder.
  Sources: <https://www.magnetforensics.com/docs/axiom/html/Content/en-us/sharing-evidence/portable-case/create-portable-case.htm>,
  <https://www.magnetforensics.com/docs/axiom/html/Content/en-us/sharing-evidence/portable-case/share-portable-case.htm>,
  <https://magnetforensics.com/blog/deep-dive-on-portable-case-part-2>.
  No public schema was found. That `.mfdb` is SQLite is a community observation **(unverified)**.
- **What maps to the device:** almost nothing. The case holds AXIOM-**parsed** artefacts and selected attachments, not
  the device file system. Ingesting it natively would mean re-implementing AXIOM's artefact model for each version.
  Not worth it.
- **Export route (b):** ingest the original evidence (GrayKey/UFED/ACQUIRE output) that the case was built from. For
  parsed results only, use AXIOM's XML/CSV/load-file exports.
  Source: <https://www.magnetforensics.com/docs/axiom/html/Content/en-us/sharing-evidence/exporting-wizard.htm>.
- **Magnet ACQUIRE:**
  - The Android "Quick" image is a ZIP with `adb-data.tar` (the ADB backup payload), `sdcard/`, `Agent Data/`
    (`calendar.db`, `mmssms.db`, ...), `activity_log.txt` and `image_info.txt`. That description dates from 2017 and
    may have changed **(unverified for current versions)**.
  - The iOS Quick image is an iTunes backup plus extras. Full images are `.zip`/`.tar`; physical images are raw.
  - Sources: <https://www.digitalforensics.com/blog/articles/mobile-forensics-ufed-vs-magnet-acquire/>,
    <https://www.magnetforensics.com/blog/announcing-magnet-acquire-a-new-forensic-tool-for-imaging-smartphones/>.
  - **Recommendation (a):** recognise `image_info.txt` (device, times, hashes) in `mobile_detect.py`. Route
    `adb-data.tar` through the existing ADB member mapping (`apps/<pkg>/...`). Small.

### GrayKey (Magnet)

- Output: `files_full.zip` (the FFS to use), optional `mem.zip` (process memory, AFU), `keychain.plist`,
  `passwords.txt`, and a PDF report. The keychain can also sit inside `filesystem1/` in the extraction zip.
  Sources: <https://www.magnetforensics.com/blog/how-to-get-the-most-out-of-your-graykey-extractions/>,
  <https://www.magnetforensics.com/blog/loading-graykey-images-into-magnet-axiom/>.
- Already covered by the FFS zip path (`docs/MOBILE.md`). The gaps are: a `keychain.plist` reader (credentials and
  app decryption keys), reading device facts from the report, and ignoring `mem.zip` or flagging it as memory.

### Elcomsoft (iOS Forensic Toolkit, Phone Breaker / Phone Viewer)

- EIFT agent extraction writes `data.tar` (user partition), an optional `system.tar`, and `keychain.xml`. Elcomsoft
  itself points to iLEAPP for analysing the tar.
  Sources: <https://blog.elcomsoft.com/2022/11/ios-forensic-toolkit-8-extraction-agent-cheat-sheet/>,
  <https://blog.elcomsoft.com/2022/06/full-file-system-and-keychain-acquisition-what-when-and-how/>.
- Phone Breaker downloads iCloud backups in iTunes format, which is already supported. Its synced-data downloads
  (iCloud Photos, keychain, messages) use Elcomsoft's own formats and are not covered here.
- **Recommendation (a):** add a `keychain.xml` reader (S) and recognise the EIFT tar pair as one device.

### Belkasoft

- Belkasoft X writes iOS acquisitions as a TAR "including keychain". It accepts DAR (Disk ARchiver) images, which are
  "becoming more popular" for mobile data. Its mobile inputs include agent backups, OFB and UFED images, and chip-off
  dumps.
  Sources: <https://belkasoft.com/iOS>, <https://belkasoft.com/whats_new_in_belkax_1_4>, <https://belkasoft.com/x_mobile>.
- No case-file extension (`.bec`/`.belk`) could be confirmed. "BEC" is the old product name (Belkasoft Evidence
  Center). The case is read with the free Belkasoft Evidence Reader.
- **DAR:** the format is documented by the open-source `dar`/`libdar` project (GPL: read for knowledge, do not copy).
  A clean-room reader is M effort. Wait until a user actually brings a DAR file.

### MOBILedit (Compelson)

- The native backup is `mobiledit_backup.xml` plus a folder of phone files. The docs disagree on its name
  (`backup_files` vs `phone_files`). It can also be packed as a `.mobiledit` package, optionally encrypted by the
  operator. A separate **export XML** (`mobiledit_export.xml` + `mobiledit_export_files/`) has a published spec for
  third-party developers. Importantly, MOBILedit can export **Cellebrite UFDR and CLBX**.
  Sources: <https://forensic.manuals.mobiledit.com/MM/mobiledit-backups>,
  <https://forensic.manuals.mobiledit.com/MM/outputs-reports-exports-and-backups>,
  <https://forensic.manuals.mobiledit.com/MM/mobiledit-export-xml-documentation>.
  No `.mbk` extension was found.
- **Recommendation (b):** "Export → CLBX" (for the file system) or "UFDR". Both are already supported. Parsing the
  documented export XML natively is optional (M).

### Huawei HiSuite / KoBackup

- The backup is a folder:
  - `info.xml`, which holds the key material: `e_perbackupkey`, `pwkey_salt`, `checkMsg`, and per-file `encMsgV3`
  - category databases such as `contact.db` and `sms.db`
  - per-app `<package>.tar` (split as `.tar.0`, `.tar.1`, ... in newer versions) and `.apk`
  - media folders
- **Encryption** (from `kobackupdec`):
  - The user password goes through PBKDF2-HMAC-SHA256 (salt = `pwkey_salt[:16]`) and AES-GCM (nonce =
    `pwkey_salt[16:]`) to unwrap the 32-byte backup key.
  - `checkMsg` verifies the password.
  - Each file is AES-CTR with a key from PBKDF2(backup key, `encMsgV3[:32]`).
  - The newer split format (`backupVersion=31`) uses PBKDF2 with 10,000 iterations and AES-256-GCM per part, with
    a 16-byte trailing tag.
  - HiSuite's self-generated password is **not** supported.
  - HiSuite ≤ 9.1.0.305 had a brute-forceable password weakness (CVE-2019-5263).
- Sources: <https://github.com/RealityNet/kobackupdec> (MIT; README says it is end-of-life and seeking a maintainer),
  <https://belkasoft.com/analyzing_hisuite_backups_with_belkasoft_evidence_center>,
  <https://prog.world/forensic-analysis-of-hisuite-backups/> (mirror of <https://habr.com/ru/post/491122/>),
  <https://nvd.nist.gov/vuln/detail/CVE-2019-5263>, <https://hashcat.net/forum/thread-8782.html>.
- **What maps to the device:** `data/data/<pkg>` (from the tars), `storage/` (media), and `data/app`. The `db/*.db`
  files are Huawei's own backup schema (contacts, SMS, call log) and need small dedicated decoders.
- **Recommendation (a):** a new `hisuite_backup.py` container that uses the case password list, as iTunes and ADB
  already do. The MIT licence allows porting with attribution. India has many Huawei/Honor devices, so this is
  worthwhile. M effort, plus `db/` decoders.

### Xiaomi MIUI backup (`.bak`)

- Backups live in `MIUI/backup/AllBackup/<date>_Backup/` as per-app `.bak` files plus a descriptor. John the Ripper's
  `androidbackup2john.py` handles "Xiaomi-MIUI backup" by skipping lines until `ANDROID BACKUP\n`. This implies a
  short MIUI text header followed by a standard ADB backup stream. The comment calls it an "untested hack".
  MOBILedit has a dedicated "Xiaomi MIUI backup" acquisition.
  Sources: <https://raw.githubusercontent.com/openwall/john/bleeding-jumbo/run/androidbackup2john.py>,
  <https://forensic.manuals.mobiledit.com/MM/xiaomi-miui-backup>, <https://miuirom.org/updates/xiaomi-backup>.
- **Recommendation (a):** in `adb_backup.py`, accept a file that contains `ANDROID BACKUP\n` within the first few KB.
  Map the members the same way. Record the MIUI header fields (package, version) as metadata. S effort. Confirm with
  a sample.

### Samsung Smart Switch

- Mobile app backups are `.bk`. PC/Mac backups are folders of per-category encrypted files (MOBILedit mentions
  `.json` for PC/Mac).
- Published research describes the encryption:
  - AES-256-CBC with a fixed IV and key in older versions.
  - PBKDF2 from a user PIN in others.
  - A changed scheme from PC Smart Switch 4.2.20113.5 onwards.
  - The file structure changes between updates.
- Oxygen (13.2+) and MOBILedit import Smart Switch backups when the password is known. MOBILedit supports only
  mobile-created `.bk`.
- Sources:
  - Park, Kim, Kim, *Digital Investigation* 26 (2018) 63–71, doi:10.1016/j.diin.2018.05.006
  - <https://www.sciencedirect.com/science/article/abs/pii/S2666281720302407>
  - <https://www.sciencedirect.com/science/article/abs/pii/S2666281721002353>
  - <https://forensic.manuals.mobiledit.com/MM/samsung-smart-switch-backup>
  - <https://www.forensicfocus.com/news/oxygen-forensic-detective-13-2-introduces-import-of-samsung-smart-switch-backups/>
  - Unvetted community tool: <https://xdaforums.com/t/tool-windows-smartswitch-backup-analyzer-recover-contacts-sms-samsung-notes-photos-more-from-a-smart-switch-pc-backup.4802707/>
- **Recommendation:** (b) now. Native support is L effort, version-fragile, and depends on samples from several Smart
  Switch versions. Using keys hard-coded in Samsung's software also raises the circumvention question below.

### Oppo / Realme / Vivo (Clone Phone, local backup, EasyShare)

- No public format documentation or decryption research was found. One security paper ("clone2pwn",
  <https://tugraz.elsevierpure.com/en/publications/clone2pwn-a-systematic-security-analysis-of-data-migration-tools->)
  studies these migration tools, but only the abstract was available.
- **Recommendation:** (c) for now. Ask for an FFS or UFDR from a forensic tool. Revisit if a sample and the clone2pwn
  paper become available.

### Generic Android full-file-system archives

- Already supported. ALEAPP (MIT, <https://github.com/abrignoni/ALEAPP>) accepts zip, tar (including `.tar.xz`), gz,
  and folders. That is a good checklist for the compressed and split variants Case Analyser should also accept:
  `.tar.gz`, `.tar.xz`, `.tar.0/.1`. iLEAPP (MIT, <https://github.com/abrignoni/iLEAPP>) is the iOS counterpart.

## Legal considerations (notes, not legal advice)

- **EULAs:** MSAB, Magnet, Oxygen and Belkasoft licences generally restrict reverse engineering of their software.
  Reading a container that the vendor already documents, or that is a plain ZIP or TAR, is not reverse engineering of
  their software. Using a vendor's DLLs outside their product (as `xry-extract` does) is governed by that vendor's
  licence and should be the user's own decision, not something Case Analyser ships.
- **India:** Section 52(1)(ab) of the Copyright Act, 1957 allows acts needed to obtain information essential for
  interoperability of an independently created program, where that information is not otherwise readily available.
  There is no DMCA-1201-style anti-circumvention rule for this situation. Section 65A covers technological protection
  measures, but it is aimed at protecting copyrighted works.
- **Practice:**
  - Decrypt only with a password or key the investigator lawfully holds: Huawei, iTunes and ADB backup passwords in
    the case password list.
  - Do not ship vendor master keys or crack vendor encryption (MSAB `.xry`, Oxygen `.ofbx` passwords, Samsung fixed
    keys) without legal sign-off.
- **Evidence handling:** route (b) adds a conversion step. The guidance should tell users to record the vendor tool
  version and export settings and to keep the export hashes. This feeds the electronic-record certificate under
  Bharatiya Sakshya Adhiniyam, 2023, s.63.

## Suggested order of work

1. **Cheap container wins (S each):** `.ofb` as ZIP; MIUI `.bak` via `adb_backup.py`; Magnet ACQUIRE
   `image_info.txt` + `adb-data.tar`; GrayKey `keychain.plist` and EIFT `keychain.xml` readers.
2. **Huawei HiSuite/KoBackup decryption (M):** password-based, MIT reference implementation, and high relevance for
   Indian casework.
3. **"Recognise and guide" for formats that cannot be parsed (S):** sniff `.xry`/`.xrycase`, `.ofbx`/`.ofbr`,
   `Case.mfdb`/portable case, the MOBILedit package and Smart Switch. Show a clear message with the exact vendor export
   steps (XAMN "Reflect original path", Oxygen file-system archive, MOBILedit CLBX/UFDR, AXIOM source images) instead
   of a generic "unsupported" error. Document the steps in `docs/MOBILE.md`.
4. **Later, if users ask:** XRY text reports (Autopsy as reference), DAR, the MOBILedit export XML, Smart Switch.
5. **Before any of this:** collect real samples for each format. Every structure claim above needs confirming against
   a real file.
