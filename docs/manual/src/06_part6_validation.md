# Validation

How the tool is tested, the published reference results, and - collected in one table - everything the project's own validation notes say still needs real-data validation before court use.

## Validation approach

Courts and approval committees ask whether a tool was tested on data whose correct result is known, and whether it
gave that result. Case Analyser's validation is described in `docs/validation/validation-plan.md`, which follows the
structure of common tool-validation practice (NIST CFTT methodology, SWGDE recommendations, ISO/IEC 17025 clause 7.2.2
method validation): define requirements for the intended use; define test cases with ground truth; state expected
results and acceptance criteria before running; record actual results, environment and tool version; show
repeatability; record known limitations; have a competent person review and **sign off**.

> **Important:** nothing in the validation plan or in a validation report is an accreditation or a certification.
> Conformance with the frameworks named above has **not been assessed**; they are named only to explain the structure.

### Intended use and scope of the automated suite

**In scope**: processing of logical folders (hashing of every file, expansion of archives, mail stores, e-mails and
embedded objects with hashing of every member); type identification, text and metadata extraction for the formats in
the coverage report; e-mail parsing and threading; entity extraction (IBAN, cards, crypto addresses, phone numbers);
keyword search; reporting of items that could not be processed; integrity (content store, source manifests, audit
chain).

**Not in scope of the general suite** (validated separately or still to be validated): disk-image parsing, OCR
accuracy, Windows / Google Takeout artifact interpretation, picture similarity, near-duplicate grouping, prioritised
review models, translation.

| ID | Requirement | Test cases |
|---|---|---|
| R1 | Every file in the evidence source is recorded (nothing silently skipped) | DS-01 |
| R2 | SHA-256 / MD5 / size of every file and member equal an independent calculation | DS-02, DS-03 |
| R3 | Financial identifiers present in the data are extracted | DS-04.* |
| R4 | E-mails are parsed and counted correctly; conversations grouped consistently | DS-05, DS-06 |
| R5 | Items are classified consistently (category counts) | DS-07 |
| R6 | Items that cannot be processed are reported with a status, never skipped | DS-08 |
| R7 | Keyword search finds the expected items for a fixed term list | DS-09 |
| R8 | Each format in the corpus reaches at least its recorded support level | FC-001 … |
| R9 | Processing the same input twice gives the same content results | DT-01 … DT-10 |
| R10 | The case is self-verifying: audit chain, stored natives, evidence manifests; tampering is detected | IN-01 … IN-04 |

**Ground truth.** The fictional "Operation Silver Harbour" data set (fixed seed; about 251 files in 4 evidence folders,
nested zip/7z/tar/gz, mbox/eml/PST, scans, and traps: an unknown-password 7z, a corrupt zip, an extension mismatch) is
checked against values computed independently by `demo/verify_demo_data.py`; the format corpus (`tests/corpus`, 211
real-world and synthetic files with provenance and licences) against a minimum support level per file.

**Acceptance.** Every test case PASS; INFO is reported but not a criterion; a SKIP must be justified; any FAIL blocks
the release for the affected function until explained and fixed or recorded as a known limitation by the approving
officer. Baseline values (category counts, entity sets, keyword hits) come from an earlier run of the tool: they
detect changes but are not independent proof until a person has reviewed them.

**Repeatability.** Suite DT processes the same source twice with different worker counts and compares items, stored
content, text, entities, e-mails, threads, manifests and keyword hits. Byte identity of `case.db` is not expected or
claimed (it contains processing timestamps and stores content in completion order); content identity is.

### Running the suite

```
python tools/validate.py --examiner "Name, Designation"     # all suites: demo, corpus, determinism, integrity, images
python tools/validate.py --suites demo,integrity --out ./validation-out
python tools/validate.py --ocr                              # include OCR (results then depend on the OCR engine)
python tools/validate.py --components                       # regenerate the third-party component list
```

or *Tools › Court readiness › Validation* in Case Examiner. The run produces `validation/reports/validation-report-
<stamp>.pdf` and `.json`; the report records the operating system, Python, SQLite, every installed library with the
SHA-256 of its RECORD file, the OCR engine and the tool version with its git commit, every test case, the known
limitations and a sign-off block. OCR is off by default so results do not depend on the installed OCR engine.

**Re-validation** is required for every release, after updating Python libraries or bundled tools (Tesseract, 7-Zip),
on a new operating-system version, and whenever a FAIL is fixed. A source installation and a frozen (PyInstaller)
build must each be validated.

## Disk-image validation

The disk-image engine and carving have their own runner, `validation/image_validation.py` (suite `images`, about
15 s). Its rule is that **the ground truth never comes from the code under test**:

| Truth source | Used for |
|---|---|
| `synth_truth.json`, written by the image builder from the data it put on the disks with the operating system's own tools (ntfs-3g, mtools, exfat-fuse, debugfs, sfdisk, ewfacquire) | synthetic MBR image (NTFS, ext4, FAT16, exFAT, FAT12), GPT/FAT32 image, the E01 of the MBR image |
| published dfVFS test data | ext2 in E01 / split E01 / VMDK / VHD / VHDX / QCOW2 / split raw, ext4, GPT, MBR, FAT12, HFS+, APFS, LUKS, BitLocker To Go |
| plain concatenation of split raw files | media hashes and the MD5 stored in an E01 |
| libfsfat, libvsgpt | FAT listings and contents; GPT partitions (second implementations) |
| a separate MBR/EBR parser written for validation | MBR and extended partitions |
| a planted carving image (files written at known offsets into noise-filled free space) | carving recall and precision, partial detection, deduplication, SQLite record recovery |

Compared per image and volume: file and directory listing, sizes and entry kinds, deleted/allocated/orphan flags,
content SHA-256 (live and recoverable deleted files), alternate data streams, timestamps (NTFS/ext exact, FAT/exFAT
within 2 s), partition table and volume offsets, media size and hash, acquisition hashes and the verification result.

| Carving metric | Acceptance | Measured (as documented) |
|---|---|---|
| Intact recall | ≥ 0.95 | 15/15 = 1.00 |
| Partial detection | all partial plants flagged partial with the intact prefix | 4/4 |
| Precision | ≥ 0.90 and no decoy kept | 19/19 = 1.00; 0/8 decoys |
| SQLite deleted-record recovery (best effort) | ≥ 50 % | 37/69 rows |

> **Limit:** fixture images are small (at most 80 MB) with few files. Carving precision on real disks is lower than
> on the planted image because real free space contains many fragments of earlier files; partial files are flagged,
> never presented as complete.

## Public reference images (DFTT)

The internal suites use data the project generated. `tools/validate_reference.py` adds **third-party reference
images** and compares Case Analyser's results with the **publisher's own answer key**
(`docs/validation/reference-datasets.md`). The images are not in the repository; the examiner downloads them (or lets
the tool download them) on their own machine. The harness verifies the image MD5 against the published value and stops
if it differs.

Rules for expected values: every expected value is copied from the publisher's answer key with a source reference;
where the publisher gives no machine-checkable answer the check is MANUAL; checks outside the tool's documented scope
(for example keyword hits in slack or unallocated space, which the indexed search does not read) are N/A, not PASS.
Each report (JSON, HTML, PDF) records dataset provenance, computed and published hashes, tool version and commit,
settings, machine, timing, every check and a sign-off block. Processing uses the `full_carve` profile with OCR off.

| Result code | Meaning |
|---|---|
| PASS | the tool's result equals the published answer |
| FAIL | it differs, or nothing was found (the row shows what the tool produced) |
| INFO | informational check; no published pass criterion |
| N/A | the answer key places the hit outside the tool's documented scope |
| MANUAL | the examiner must review and record the result |
| SKIP | not evaluated (hash mismatch or processing failure) |

### Results

The twelve Digital Forensics Tool Testing images (DFTT, Brian Carrier; carving tests by Nick Mikus) were downloaded and
MD5-verified in the development environment on 2026-12-18. The first run found failures in #1, #2, #3, #4, #6, #9,
#11 and #12; fixes followed (`docs/validation/dftt-fixes.md`, `recovery-parity.md`, `carving-engine.md`). The table
below is from **one complete run of all twelve images on 2026-12-19** (`tools/validate_reference.py --dataset all`)
against the code of this documentation build:

| DFTT image | Tests | Result (run of 2026-12-19) |
|---|---|---|
| #1 extended partitions | 6 FAT16 volumes in an extended partition with a third EBR entry | **PASS** 3, MANUAL 1 - all 6 volumes at the published start sectors |
| #2 FAT keyword search | strings in files, deleted file, case-insensitive, grep regexes | **PASS** 17, N/A 7 |
| #3 NTFS keyword search | resident/non-resident, deleted, ADS on files and directories | **PASS** 12, N/A 6 - including the deleted `file-n-2.dat` recovered from `$LogFile` |
| #4 ext3 keyword search | file, fragmented, deleted, slack, journal | **PASS** 6, N/A 4 - deleted `/file3` recovered from the journal copy of its inode |
| #5 FAT daylight saving | FAT local-time handling | **PASS** 5, MANUAL 2 (times checked by the examiner) |
| #6 FAT undelete | deleted file recovery, contiguous and fragmented | **FAIL 3, PASS 8 (documented exception)** - the three fragmented deleted files give exactly the publisher's "contiguous assumption" MD5, as other tools do; they are now flagged *fragmentation suspected*. Contiguous files and deleted directories PASS |
| #7 NTFS undelete | resident, ADS, fragmented, orphan | **PASS** 14, MANUAL 1 - all 11 deleted files, directories and ADS recovered with the published MD5 |
| #8 JPEG search | wrong extensions, deleted, in ZIP/tar.gz/DOC, ADS, decoys | **PASS** 16, INFO 3, MANUAL 2 |
| #9 FAT volume label | volume-label entries holding data | **PASS** 6, INFO 1, MANUAL 1 - data behind the label entries recovered (MD5 match), keyword found |
| #10 NTFS autodetect | two file systems in one partition | **PASS** 12, INFO 10, MANUAL 4 - no warning about the second file system; the examiner records this |
| #11 FAT carving | DOC, XLS, PPT, PDF, JPEG, GIF, WAV, MOV, WMV, ZIP; corrupted boot sector | **FAIL 1, PASS 16, INFO 2 (documented exception)** - 13 of 14 required files byte-identical. `enterprise.wav` is carved as 318,894 bytes (8 + RIFF size); the published file is 318,895 bytes, one byte beyond every length recorded in the file, so it is reported as a FAIL, not padded to match |
| #12 ext2 carving | indirect blocks between data blocks | **PASS** 13, INFO 1 - all 10 files byte-identical |

**Summary: 10 of 12 DFTT images pass; the two exceptions (#6 and #11) are documented and explained above.** DFTT #13
(memory images) is not included because Case Analyser does no memory analysis.

![First page of a reference validation report (DFTT #11, an earlier run): dataset provenance, published and computed hashes, tool version, settings, machine and timing.](img/v-refreport.jpg){width=70%}

> **Limit:** these results come from a run in the development environment (Linux), not from the installed Windows
> release; **re-run the harness on the installed release before quoting any result**. The MANUAL items (#5, #7, #8,
> #10) must be reviewed and recorded by the examiner on the printed report. A PASS on a reference dataset shows
> agreement on that dataset only; it is not a general accreditation.

### Datasets not yet transcribed

The NIST CFReDS Hacking Case and Data Leakage Case, the NIST CFTT deleted-file-recovery, string-search and
file-carving images, the DFRWS 2006 and 2007 carving challenges and Joshua Hickman's Android 10 and iOS 13 reference
images are defined with status *answer-key pending*: their answer keys have not been transcribed, so their verdict can
never be better than INCOMPLETE. A transcription must be reviewed by a second person against the source document
before it is used.

## What still needs real-data validation

The following table collects the "not verified" / "needs real-data validation" sections of every validation note in
`docs/validation/`. Unless stated otherwise, the feature has been tested on synthetic data only.

| Area | Still to be validated on real data | Source |
|---|---|---|
| Disk images (general) | not covered by the general validation suite; exFAT, HFS+, LUKS, VSS are beta and APFS / F2FS experimental | `images.md`, `known-limitations.md` |
| DFTT-related fixes | index size and processing time on large real disks with many unidentified binaries | `dftt-fixes.md` |
| Forensic imaging | Windows physical drives and volumes (never run on Windows), macOS devices, failing disks, > 2 TiB / 4Kn / NVMe disks; opening produced E01s in EnCase, FTK Imager, X-Ways and Autopsy | `acquisition.md` |
| Logical images | L01 from EnCase/FTK, Lx01, AD1 v3, multi-source AD1, AD1 with NTFS metadata, encrypted AD1 | `logical-images.md` |
| APFS extended | Time Machine snapshots, deleted files, FileVault; scan timing on large containers | `apfs-extended.md` |
| F2FS | userdata images from several vendors / kernels with known deleted files; images > 64 GB | `f2fs.md` |
| Volume systems | Windows dynamic disks, mdadm arrays, distribution LVM, VeraCrypt 1.26 / TrueCrypt 7.1a, hardware RAID controllers, Storage Spaces | `volume-systems.md` |
| Raw search | large NTFS volumes, E01 with read errors, BitLocker volumes, exFAT, GPT with many partitions | `rawsearch.md` |
| Recovery / carving | carving precision on real disks; fragmented media not reassembled; formats not carved (BigTIFF, several camera raws, Wave64, CAF, RealMedia) | `images.md`, `carving-media.md`, `recovery-parity.md` |
| Hex templates | examiner review of field labels against vendor documentation on real samples | `hextemplates.md` |
| Super timeline | MACB merging and $FN times against X-Ways / plaso on real NTFS; density thresholds | `supertimeline.md` |
| OS artifacts | tracev3 against `log show`; ShimCache layouts; Defender / WMI string methods; AnyDesk / TeamViewer time zones; TaskCache layouts; systemd journal; FSEvents v3, sfl3 | `os-artifacts.md` |
| File provenance | real Windows 10/11 images (downloads + MOTW, LNK on USB, Amcache) and phone extractions with shared media | `connections.md` |
| Threat analysis | Sigma subset coverage on SigmaHQ rules vs a reference engine; YARA time/memory on large cases; entropy thresholds on known containers | `threat.md` |
| Mobile containers | real CLBX 0.3.x, UFD/UFDX from UFED 7.x / Inseyets, encrypted iTunes backups iOS 12-18, ADB backups Android 4-12, GrayKey / Elcomsoft / Magnet / UFED file dumps | `mobile-containers.md` |
| Mobile evidence entry | real UFDR, CLBX, UFD+ZIP, UFDX, iTunes, ADB, GrayKey / Elcomsoft outputs: probe fields, password checks, acquisition hashes | `mobile-evidence-entry.md` |
| Android app decoders | every decoder (WhatsApp, SMS/MMS, contacts, call log, Telegram, Instagram, Messenger, Truecaller, Gmail, Google Maps, PhonePe, Paytm, Google Pay …) on reference images, with app versions recorded | `mobile-android.md` |
| iOS app decoders | CallHistory, WhatsApp (incl. `@lid` JIDs - LID mapping not implemented), KnowledgeC, Biome, routined, Photos, NoteStore, applicationState; timestamps against the device display | `mobile-ios.md` |
| SQLite sidecars | real WAL files (WhatsApp, SMS), TRUNCATE / PERSIST journals, database and WAL in different containers | `mobile-plumbing.md` |
| Huawei / Honor backups | the decryption scheme on real KoBackup / HiSuite backups of several versions; record counts, time zone, tar layout, wrong password | `huawei-backup.md` |
| Oxygen backups | OFB / OFBX / OFBR samples (logical, physical, iOS, password-protected) with Oxygen's own report | `oxygen-backup.md` |
| Vendor formats | MIUI `.bak` headers, Magnet ACQUIRE layout, GrayKey / EIFT keychain structure, XRY signature, Smart Switch and Oppo/Vivo names | `vendor-formats.md` |
| Devices & apps | key names of real device / app / finance records; response time with 100k+ app records | `mobile-devices-ui.md` |
| App Finder | precision and recall per app on reference images | `app-finder.md` |
| Persons / co-location | suggestion precision on real handsets; field names from every parser; UPI handle heuristics; co-location ground truth | `persons.md` |
| Faces | precision / recall at several thresholds on a consented, representative South-Asian photo set; very large cases | `faces.md` |
| Speech-to-text / translation | quality on real case audio and Hinglish text; GPU path on real hardware | `transcription.md`, `translation.md`, `speed.md` |
| AI assistant | quality on real, representative case data (Hinglish chats); GPU offload | `assistant.md` |
| Two-phase processing / estimates | equivalence on a real corpus with workers > 0 and disk images; estimate calibration per machine | `speed.md` |
| TAR | recall estimates on a real, already-reviewed Indian-language case; build time and memory at ≥ 1 M documents | `tar.md` |
| Case templates | hit rates on real closed cases (false positives) and on cases of the crime type (recall); native-speaker review of terms | `templates.md` |
| Bulk tagging | preview / apply / undo timing at 0.5-1 M items; hash and path lists exported by other tools | `bulk-tagging.md` |
| Record tags, tag statistics | filter performance with millions of records; very large tag sets; keyboard handling in WebView2 with non-US layouts / IME | `artifact-tags.md`, `tag-shortcuts-stats.md` |
| Key evidence | verification after real re-processing; package size with large natives; Word/PDF layout of very long messages; agency certificate wording | `key-evidence.md` |
| Data export | real E01s with many listed-only files; exFAT/NTFS destinations on Windows; Explorer / WinZip / WinRAR for AES and split volumes; real WhatsApp / Telegram / iOS / UFDR attachment resolution | `data-export.md` |
| Exhibit details | real E01/Ex01 headers from EnCase, FTK Imager, Tableau, Guymager; serial formatting vs Windows / X-Ways; multi-protector encryption; real mobile reports | `exhibit.md` |
| Digital signatures | real ePass2003, PROXKey and mToken tokens on Windows; Adobe Acrobat with the CCA root; independent `.p7s` verification; a real RFC 3161 TSA | `signing.md` |
| Case diary, peer review | clock accuracy; Indic-script rendering of long entries; agency checklists | `diary.md`, `qa_review.md` |
| Section 63 certificate | statutory wording and the open legal points (to be supplied and decided by the agency and its legal counsel) | `section63-notes.md` |
| Media artifacts | real thumbcache (incl. Windows 8/8.1), Quick Look pixel order and macOS 10.15+ layout, Chrome / Edge / Firefox / Safari caches of several versions, real Motion Photos | `media-artifacts.md` |
| Documents activity | Windows 11 Notepad tab state across Notepad versions; Google Docs offline; real Office / Acrobat / Foxit MRU layouts | `document-artifacts.md` |
| Encryption and credentials | DPAPI against real Windows material (local and domain accounts, Vista-11); credential / vault layouts per Windows build; macOS keychain attributes; anti-forensics catalogue false positives | `crypto-credentials.md` |
| Plugins | throughput on large cases; Windows/macOS worker behaviour; real third-party packages | `plugins.md` |
| Re-queuing an ingest | large real cases; there is no UI button yet (API only) | `requeue_ingest.md` |
| Installer and updater | the setup exe, portable tools path, WebView2 install, uninstall and zip updater on real Windows 10 and 11 | `docs/INSTALLER.md` |

## Known limitations

`docs/validation/known-limitations.md` is maintained with each release and repeated in every validation report. In
summary:

* **Scope.** The validated workflow is **logical folders**. Acquisition, physical extraction, carving of deleted data
  and decryption of unknown passwords are outside the validated scope; disk-image support must be validated
  separately before it is relied on. Windows / Google Takeout artifact interpretation, picture similarity,
  near-duplicate grouping, prioritised review and translation are examination aids whose output must be verified
  against the source item.
* **Formats.** Formats rated Partial, Detected or Text+metadata are processed with that limitation. No sample was
  available for ANSI PST, DBX, NSF, EDB, OXPS, ISCII text and OOXML Strict DOCX/PPTX; real OLM, Eudora, Zimbra,
  Thunderbird `.msf` and real OST were tested only with synthetic or derived samples. Encrypted items are reported and
  not examined unless the password is supplied.
* **Extraction and search.** OCR results depend on the engine, version and language data (OCR is excluded from the
  default validation run). Entity extraction can produce false positives and negatives. Keyword hits depend on the
  extracted text. Times are stored in UTC; file-system times of loose files are those of the copy that was processed.
* **Integrity.** The audit log is tamper-evident, not tamper-proof (keep the chain head outside the case). The quick
  integrity check samples; the full checks re-hash everything.
* **Section 63.** The generated document is a draft template without the statutory wording. Devanagari text in
  certificate and validation-report PDFs is shaped (conjuncts, vowel signs) only when the optional `uharfbuzz` package
  is installed.
* **Validation suite.** Baseline values detect changes but are not independent proof until reviewed. The suite
  validates the installation it runs on. Byte identity of the case database between runs is not achieved; content
  identity is.

## Most recently added features

The four features below were the last added before this documentation build. They are part of the commit printed on
the title page and are described in this manual:

| Feature | Described in | Validation note |
|---|---|---|
| Technical details of exhibits | *Technical details of exhibits* (Part IV) | `docs/validation/exhibit.md` |
| Media artifacts | *Media artifacts* (Part III) | `docs/validation/media-artifacts.md` |
| Documents activity (document artifacts) | *Documents activity* (Part III) | `docs/validation/document-artifacts.md` |
| Encryption and credentials | *Encryption and credentials* (Part III) | `docs/validation/crypto-credentials.md` |

All four are validated on synthetic data only. As the newest features they are the most likely to change; rebuild this
manual (`docs/manual/build_manual.py`) from the release that is installed.
