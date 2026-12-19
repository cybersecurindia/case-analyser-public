# Appendices

Supported formats, record types, keyboard shortcuts, glossary, third-party licences, troubleshooting.

## Supported formats

This appendix summarises the formats named in `docs/FORMATS.md` (generated coverage report), `docs/IMAGES.md`,
`docs/MOBILE.md`, `docs/validation/logical-images.md`, `volume-systems.md` and the README. Support levels for documents
and mail are those measured in the last coverage run (Full / Text+metadata / Partial / Detected, see *The item detail
pane and viewers*).

### Documents

| Group | Full | Text+metadata | Partial / Detected |
|---|---|---|---|
| Word processing | DOC (Word 6, 95, 97-2003, password-protected, with OLE objects), DOCX/DOCM/DOTX/DOTM (incl. password-protected agile encryption, document protection, embedded OLE/PDF), ODT/OTT/FODT, RTF, HWP 5, Pages '09, StarOffice SXW/STW, WordprocessingML 2003 XML | WordPerfect 5.1 / 6+, MS Works WPS, MS Write, Pages 2013, UOT | Publisher PUB (strings); RC4-encrypted DOC (detected) |
| Spreadsheets | XLS (BIFF4/5/8, Excel 95, password-protected, macros), XLSX/XLSM/XLSB/XLTX (incl. OOXML Strict, password-protected, embedded objects), ODS/OTS/FODS, CSV/TSV, SYLK, SpreadsheetML 2003, Lotus 1-2-3 WK1, Quattro Pro WB2, Works XLR, StarOffice SXC | Numbers '09 / 2013 | encrypted XLSB (detected) |
| Presentations | PPT (with embedded objects), PPTX/PPTM/PPSX/POTX/POTM (incl. password-protected), PPS, ODP/OTP/FODP, StarOffice SXI | Keynote '09 / 2013 | encrypted PPT (detected) |
| Other documents | PDF (incl. AES-256 and other encryption with a supplied password, scanned image-only, file attachments), XPS, EPUB, MOBI, AZW3, iBooks, FB2, HTML/XHTML/MHT/MHTML, Safari webarchive, TXT in many encodings (UTF-8/16, Windows-125x, CP866, Shift_JIS, Devanagari UTF-8), Markdown, reStructuredText, LaTeX, BibTeX, JSON, YAML, XML, RDF, Jupyter notebooks, ODG, ODF formula, VSDX, IDML, Access MDB/ACCDB, dBase DBF, vCard, iCalendar/vCalendar | CHM, ODB | DjVu, FrameMaker MIF, MS Project MPP, OneNote ONE, Visio VSD (strings); PDF/A-1b (detected) |

### Mail

| Format | Level |
|---|---|
| EML (many variants incl. S/MIME and PGP signed, TNEF/winmail.dat, nested multipart, calendar invites, uuencode, international headers), MSG (ANSI, Unicode, embedded MSG, appointments, contacts), OFT, EMLX (Apple Mail), MBOX (mboxo, mboxrd, mboxcl2, Thunderbird, Google Takeout, Eudora MBX, Foxmail .box), Maildir, Zimbra export (tgz), OLM (Outlook for Mac), PST (Unicode), OST, P7M/P7S | Full |
| S/MIME or PGP **encrypted** e-mail, P7M enveloped data, Eudora TOC, Thunderbird `.msf` | Text+metadata |
| PGP-encrypted files | Detected |
| ANSI PST, DBX (Outlook Express), NSF (Lotus Notes), EDB (Exchange), OXPS, ISCII text, OOXML Strict DOCX/PPTX | no sample available - support not measured |

### Archives and containers

zip (incl. encrypted with supplied passwords), 7z, RAR v4/v5 (multi-volume, encrypted), tar, gz, bz2, xz, zst, CAB, ISO,
WIM, ARJ, LZH and other formats through 7-Zip; Office embedded objects; mail stores; e-mails with attachments. Every
layer is expanded recursively with depth, member, size and compression-ratio guards.

### Disk images, logical images and file systems

| Kind | Formats |
|---|---|
| Physical image containers | EWF E01/Ex01/S01, raw/dd and split raw (`.001` …), VMDK, VHD/VHDX, QCOW2; multi-image array descriptors (`.caarray`) |
| Logical images | AD1 (FTK Imager custom content image; v4 validated on a real FTK 3.4.3.3 image, v3 synthetic only; encrypted AD1 detected, not opened), L01 (synthetic only), Lx01 (not validated) |
| Partition schemes | MBR (incl. extended / logical partitions), GPT |
| Volume systems | Linux md RAID (superblocks 0.90 / 1.0 / 1.1 / 1.2), LVM2, Windows dynamic disks (LDM), Storage Spaces (detection only), hardware RAID 0/1/4/5/6/10/linear by parameters, Volume Shadow Copies |
| Encryption | BitLocker (recovery key / password), LUKS, VeraCrypt / TrueCrypt (password), APFS FileVault (password) |
| File systems | NTFS, FAT12/16/32, exFAT, ext2/3/4, HFS+, APFS (experimental; snapshots and recovered objects), F2FS (experimental; file-based encryption not decrypted) |

### Mobile extractions and backups

| Format | Notes |
|---|---|
| Cellebrite UFDR (reader report) | decoded records + files; hash check of tagged files |
| Cellebrite CLBX (full file system) | original paths and times |
| Cellebrite UFD / UFDX descriptors with dump ZIPs | re-rooted to device paths; SHA-256 check |
| iTunes / Finder backups (folder or ZIP, encrypted with password) | `Domain/relativePath` |
| Android ADB backups (`.ab`, encrypted with password), Xiaomi MIUI `.bak` | `apps/<package>/…` with on-device paths |
| Huawei / Honor HiSuite and KoBackup (folder or ZIP, encrypted with password) | decryption scheme unverified against real backups |
| Oxygen `.ofb` / `.ofbx` | device-path mapping; physical images flagged |
| GrayKey, Elcomsoft EIFT, Magnet ACQUIRE, Belkasoft, TWRP / adb file-system ZIP and TAR (compressed and split) | platform detection; keychain files read |
| WhatsApp encrypted backups (crypt12/14/15) | decrypted with a key from the case password list |
| Not readable natively (recognised, export steps shown) | MSAB XRY, Oxygen `.ofbr`, Magnet AXIOM cases, MOBILedit, Samsung Smart Switch, Oppo / Realme / OnePlus Clone Phone, Vivo EasyShare |

### Parsed sources (selection)

| Area | Sources |
|---|---|
| Browsers | Chrome / Edge, Firefox, Safari history; downloads, searches, bookmarks |
| Chats and accounts | WhatsApp (text export, Android msgstore, iOS ChatStorage), Telegram (JSON export, Android cache4.db), Signal, SMS/MMS (Android, iOS), Instagram, Messenger, Truecaller, Gmail (Android), account-data exports of Facebook, Instagram, WhatsApp, X, Snapchat, Telegram, Apple Messages, Signal; Google Takeout |
| Financial | bank / UPI SMS, PhonePe, Paytm, Google Pay, WhatsApp Pay, Tally XML exports (vouchers, ledgers) |
| System | Windows, macOS and Linux artifacts listed in *Windows and OS artifacts*; Android system databases (accounts, packages, Wi-Fi, usage stats, notifications, Bluetooth); iOS system databases (KnowledgeC, Biome, routined, Photos, Notes, Screen Time, applicationState, DataUsage, Accounts, Wi-Fi) |
| Media | EXIF / GPS of pictures, video and audio metadata; thumbnail caches, Quick Look, Live / Motion Photos, media-player history, browser caches |
| Documents and credentials | Sticky Notes, Notepad / Notepad++ buffers, Office AutoRecover and owner files, recent-document lists, Google Docs offline / Drive for desktop; BitLocker recovery keys, Credential Manager / DPAPI, Wi-Fi profiles, Chromium logins, macOS keychains |

## Record (artifact) types

Parsed records are stored as artifacts with a type and a category (`analyser/core/categories.py`).

| Source | Record types (category) |
|---|---|
| General parsers | `web.visit`, `web.download`, `web.search`, `web.bookmark` (Web History); `chat.message` (Chat); `contact` (Contacts); `calendar.event` (Calendar); `media.gps` (Picture); `db.table` (Database); `log.event` (Log) |
| Google Takeout | `chrome.autofill`, `chrome.autofill.use`, `chrome.extension`, `chrome.setting`, `activity.event`, `youtube.comment`, `youtube.subscription` (Web History); `chrome.autofill.profile`, `account.info` (Contacts); `travel.journey` (Calendar); `location.point`, `location.visit`, `location.trip`, `payment.transaction`, `maps.place`, `fit.daily`, `drive.metadata`, `takeout.archive` (Data File); `account.login`, `account.device` (Log); `note` (Text); `photos.metadata` (Picture) |
| Keychains | `account.credential` (Data File; secrets masked by default) |
| Windows | `win.system`, `win.user`, `win.mounted_device`, `win.mountpoint`, `win.network.interface`, `win.mru`, `win.shellbag`, `win.lnk`, `win.jumplist`, `win.recycle` (Data File); `win.usb`, `win.network.profile`, `win.srum.network`, `win.usn`, `win.event`, `win.evtx.record` (Log); `win.program.installed`, `win.autorun`, `win.bam`, `win.userassist`, `win.amcache`, `win.prefetch`, `win.srum.app` (Executable); `win.typed_url` (Web History) |
| NTFS history | `fs.logfile` (Log), `fs.i30_slack` (Data File) |
| OS artifacts | `win.shimcache`, `win.task`, `win.wmi`, `persistence.task`, `persistence.autostart`, `program.install` (Executable); `win.activity`, `win.defender`, `win.remote_access`, `win.powershell_history`, `win.setupapi`, `shell.command`, `os.log`, `os.logon`, `os.event`, `fs.event` (Log); `remote.ssh`, `privacy.permission`, `user.recent_item` (Data File) |
| Social account exports | `social.account`, `social.connection` (Contacts); `social.group` (Chat); `social.post`, `social.comment`, `social.search` (Web History); `social.record` (Data File) |
| Mobile (iOS / Android / UFDR) | `phone.call`, `phone.wifi`, `phone.event`, `app.usage`, `app.notification`, `device.state`, `device.bluetooth` (Log); `phone.app` (Executable); `phone.account` (Contacts); `phone.email` (Email); `phone.record`, `device.info` (Data File); `finance.transaction`, `finance.account` (Financial) |
| Recovered database records | `db.recovered_record` (Database) |
| Tally | `finance.voucher`, `finance.ledger` (Financial) |
| Media artifacts | `media.thumbnail`, `media.live_photo`, `media.motion_photo` (Picture); `media.played`, `web.video_fragment` (Video); `web.cache_object` (Web History) |
| Document artifacts | `document.note`, `document.unsaved` (Text); `document.recent`, `document.owner_file`, `document.cloud` (Data File) |
| Encryption and credentials | `crypto.recovery_key` (Encrypted); `crypto.credential`, `crypto.dpapi_masterkey` (Data File); `crypto.wifi` (Log); `crypto.browser_login` (Web History); `crypto.tool` (Executable) |
| Custom artifacts, App Finder, plugins | the definition's own type (`custom.<…>`, `custom.appfinder.<kind>`), or built-in types for accepted App Finder chats etc. |

**Item categories** (the category tree): Communication - Email, Chat, Contacts, Calendar; Documents - Word Processing,
Spreadsheet, Presentation, PDF, Text, Web Page; Media - Picture, Video, Audio; Web & Data - Web History, Database, Data
File, Log, Financial; Containers - Archive, Mail Store, Folder; Other - Executable, Encrypted, Unknown.

**Entity types**: email, phone, url, domain, ip, iban, card, btc, eth, person, org, place, aadhaar, aadhaar_vid, pan,
gstin, tan, cin, ifsc, upi, bank_account, passport, voter_id, driving_licence, vehicle, pincode, imei.

## Keyboard shortcuts

### Case Examiner (Help › Keyboard shortcuts)

| Keys | Action |
|---|---|
| Ctrl+O | Open case… |
| Ctrl+F4 | Close case |
| Ctrl+F, or / when not typing | Search (focus the search box) |
| Ctrl+1 … Ctrl+9 | Overview, Analyse, File Tree, Keywords, Entities, Communications, Timeline, Artifacts, Tags & export |
| Ctrl+Shift+1 … Ctrl+Shift+8 | Findings, Conversations, Connections, Locations, Reports, Hash sets, Search term report, Automation |
| F5 | Refresh data |
| Alt+← / Alt+→ | Back / forward |
| Ctrl+E | Export selected items… |
| Ctrl+T | Tag selected items… |
| Ctrl+B | Add to findings… |
| Ctrl+S | Save native of the current item as… |
| Ctrl+Shift+N | Open current item in a new window |
| Ctrl+Shift+R | Generate report… |
| Ctrl+W | Close an item window |
| ↑ ↓ / J K | Move through results |
| Space | Check / uncheck the current item |
| Enter | Open container |
| Esc | Clear checked items |
| 1-9 / Shift+1-9 | Toggle favourite tag / apply favourite tag and go to the next result (Analyse) |
| S | Star / unstar the current item as key evidence |
| T | Tag the selected messages (Conversations) |
| ? | Review-keys cheat sheet (Analyse) |
| Ctrl+Plus / Ctrl+Minus / Ctrl+0 | Zoom in / out / actual size |
| Ctrl+Shift+L | Toggle light / dark theme |
| Alt | Focus the menu bar |
| F1 | Query syntax |

### Review screen

| Keys | Action |
|---|---|
| 1, 2, 3 | Relevance: Relevant / Not relevant / Needs further review |
| P | Privilege field |
| H | Hot document |
| Ctrl+Enter | Save & next |

### Case Processor

| Keys | Action |
|---|---|
| Ctrl+N | New case |
| Ctrl+O | Open case… |

## Glossary

| Term | Meaning |
|---|---|
| AD1 | AccessData (FTK Imager) logical "custom content image" format |
| Aadhaar / VID | India's 12-digit unique identity number / 16-digit virtual ID; validated with the Verhoeff checksum, displayed masked and stored in the intelligence store only as a keyed hash |
| ADS | NTFS alternate data stream, e.g. `Zone.Identifier` (Mark of the Web) |
| Artifact (record) | a parsed record from inside a file: a chat message, call, web visit, registry entry, location … |
| Audit chain / chain head | the SHA-256 hash chain over the audit log; the head is the hash of the latest sealed row, to be kept outside the case as an anchor |
| BSA s.63 | Section 63 of the Bharatiya Sakshya Adhiniyam, 2023: admissibility of electronic records and the certificate in the form of its Schedule (Part A by the party, Part B by the expert); replaces Section 65B of the Indian Evidence Act, 1872 |
| CAdES / PAdES | CMS-based signature formats for any file (detached `.p7s`) / for PDF documents |
| CAL / TAR | continuous active learning / technology-assisted review |
| Carving | recovering files from unallocated space or slack by their content structure |
| CCA | Controller of Certifying Authorities, India: root of trust for DSCs; its root certificate must be imported by the user |
| CLBX | Cellebrite full-file-system container (ZIP with `metadata.msgpack`) |
| Crore / lakh | Indian number units: 1 crore = 10,000,000; 1 lakh = 100,000 |
| Custodian | the person the evidence belongs to or was seized from |
| DERIVED | computed by the tool from evidence (translation, similarity, totals); labelled and never replacing the original |
| Devanagari | the script of Hindi, Marathi and other languages |
| DPAPI | Windows Data Protection API (master keys protect stored credentials) |
| DSC | Digital Signature Certificate; Class 3 certificates on USB tokens (ePass2003, PROXKey, mToken …) via PKCS#11 |
| E01 / EWF | Expert Witness Format forensic image (EnCase); Ex01 = EWF2 |
| Elusion test | a random sample of documents not yet found relevant, coded blind to estimate how many relevant documents remain |
| Exception report | formal list of items not fully processed, with a reconciliation of every source file |
| Family | an e-mail with its attachments, or a document with its embedded objects |
| Finding | an examiner bookmark (item, record, entity or excerpt) with comment, significance and provenance snapshot |
| FIR | First Information Report (police case registration) |
| FSL | Forensic Science Laboratory |
| FTS5 / BM25 | SQLite full-text index / its ranking function |
| Hinglish | Hindi written in Latin script, often mixed with English |
| IFSC | Indian Financial System Code of a bank branch |
| IMEI / IMSI / ICCID | handset identifier / subscriber identity / SIM card serial |
| IOC | indicator of compromise (hash, domain, IP, URL …) |
| IT Act 66C / 66D | Information Technology Act, 2000 sections on identity theft / cheating by personation using a computer resource |
| IT Act s.79A | notification of Examiners of Electronic Evidence by the central government |
| Listed only | an item from a disk image recorded with path, size and times but not opened (system files in the triage and user-first profiles) |
| MACB | modified, accessed, changed (metadata), born (created) timestamps |
| Metadata carving | recovering deleted file-system records (MFT entries, directory entries, inode copies) from unallocated space |
| NDPS | Narcotic Drugs and Psychotropic Substances Act, 1985 |
| NSRL | NIST National Software Reference Library hash sets of known software (known-good) |
| PAN | Permanent Account Number (income-tax identifier) |
| POCSO | Protection of Children from Sexual Offences Act, 2012 |
| Portable case | a new, read-only case folder holding selected material, openable in the free reader |
| Project VIC / CAID | child-abuse-material hash-set formats (VICS JSON, CAID) |
| $SI / $FN | NTFS $STANDARD_INFORMATION / $FILE_NAME timestamps |
| Slack | space between the end of a file's data and the end of its last cluster |
| Source manifest SHA-256 | SHA-256 over the sorted lines "relative path, size, SHA-256" of every original file of an evidence source |
| Tally | Tally ERP 9 / TallyPrime accounting software, widely used in India |
| UAPA | Unlawful Activities (Prevention) Act, 1967 |
| UFD / UFDX / UFDR | Cellebrite extraction descriptor / multi-extraction descriptor / reader report package |
| Unallocated space | clusters not assigned to any live file |
| UPI / VPA | Unified Payments Interface / virtual payment address (e.g. `name@bank`) |
| UTR / RRN | Unique Transaction Reference / Retrieval Reference Number of a bank or UPI transaction |
| Virtual path (vpath) | `ev{N}:/path`, with `!/` for each container layer |
| VSS | Volume Shadow Copy Service ("previous versions") |
| WAL | SQLite write-ahead log; may hold records no longer in the main database |

## Third-party components and licences

The full, generated list is `docs/validation/third-party-components.md` (`python tools/validate.py --components`);
`docs/THIRD_PARTY.md` lists code and reference material whose logic or format knowledge was used. Licence strings come
from package metadata; entries marked "verify" must be checked by a person before distribution. This summary is not
legal advice.

### Programs installed alongside the application (pinned in `windows/versions.json`)

| Component | Version | Licence |
|---|---|---|
| CPython (embedded runtime) | 3.12.10 | PSF-2.0 |
| 7-Zip and 7zr.exe | 25.01 | LGPL-2.1-or-later + BSD-3-Clause parts + unRAR licence restriction |
| Tesseract OCR (UB Mannheim Windows build) | 5.4.0.20240606 | Apache-2.0 |
| Tesseract language data (English, Hindi, OSD) | 4.1.0 | Apache-2.0 |
| Microsoft Edge WebView2 Runtime | evergreen | Microsoft redistributable licence (verify terms); accepted only with a valid Authenticode signature |

### Fonts and data

| Item | Licence |
|---|---|
| Noto Sans, Noto Sans Devanagari, Noto Sans Mono (reports, certificates, this manual) | SIL Open Font License 1.1 |
| Inter, Manrope (user interface) | SIL Open Font License 1.1 |
| Natural Earth populated places and Indian gazetteers | public domain |
| IFSC bank list (razorpay/ifsc) | MIT |
| UPI handle list | compiled for Case Analyser (see `analyser/data/gazetteers/LICENCES.txt`) |

### Main Python libraries and optional components

| Component | Licence | Use |
|---|---|---|
| FastAPI, Uvicorn, pywebview, React (UI) | MIT / BSD / ISC | application framework, desktop window, user interface |
| reportlab, python-docx, xlsxwriter | BSD / MIT / BSD | PDF, Word and Excel output |
| cryptography, zstandard | Apache-2.0 or BSD / BSD | encryption, compression of the case store |
| libyal Python bindings (libewf, libvmdk, libvhdi, libqcow, libbde, libluksde, libfsapfs, libpff …) | LGPL-3.0 (dynamic use) | image containers, BitLocker, LUKS, APFS, PST/OST reading |
| pyHanko, pyhanko-certvalidator, python-pkcs11 | MIT | PAdES / CAdES signing and verification, DSC tokens (PyKCS11, GPL, is **not** used) |
| faster-whisper, CTranslate2, PyAV (bundles FFmpeg libraries) | MIT / MIT / BSD-3-Clause | speech-to-text (models downloaded on demand; FFmpeg licence note in `transcription.md`) |
| Argos translation models | MIT/CC0 or CC-BY-4.0 per model | translation (allow-list; non-commercial models refused) |
| llama-cpp-python, Qwen2.5 Instruct GGUF 0.5B/1.5B/7B | MIT; Apache-2.0 | AI assistant (optional; research/non-commercial models refused) |
| OpenCV, YuNet, SFace | Apache-2.0; MIT; Apache-2.0 | face clustering (optional; InsightFace/ArcFace weights refused) |
| yara-python / libyara, pefile | Apache-2.0 / BSD-3-Clause, MIT | threat analysis (optional) |
| PyYAML | MIT | rule and dataset files |

### Reference material used as documentation (no code copied)

iLEAPP and ALEAPP (MIT) as schema references for iOS and Android decoders; ccl_segb and the CCL ABX reader (MIT); the
CLBX specification (Cellebrite) and crush-forensics (Apache-2.0) for mobile containers; kobackupdec (MIT; decryption
logic ported) and hisuite-backup-decrypt (MIT; description used) for Huawei backups; pyad1, ad1-forensic and TRACE
descriptions for AD1; the EWF format description by Joachim Metz for the E01 writer; Linux kernel headers, the libyal
LVM documentation and the VeraCrypt specification as format documentation for volume systems; the public Sigma
specification. DFTT reference images (GPL-licensed test data) are downloaded by the user and never redistributed with or
linked into the product.

## Troubleshooting and FAQ

| Symptom / question | What to do |
|---|---|
| "Windows protected your PC" when starting the setup | the setup exe is unsigned: *More info › Run anyway*, or sign the exe with the organisation's certificate |
| Setup stopped with a download error | allow `github.com`, `codeload.github.com`, `api.nuget.org`, `pypi.org`, `files.pythonhosted.org`, `raw.githubusercontent.com`, then run the exe again (it continues), or use an offline bundle |
| "could not replace the application files" | close Case Processor and Case Examiner and run the setup again |
| WebView2 warning | the application opens in the web browser instead; install the WebView2 Runtime later |
| The application does not start | read `%LOCALAPPDATA%\CaseAnalyser\launch.log`; run the setup again (repair). Send `setup.log` with any problem report |
| Scanned PDFs are not searchable | check *System readiness* / `/api/system` for the OCR engine and language packs; `is:needs_ocr` lists scanned items processed without OCR; re-process with OCR when the engine is installed |
| RAR / CAB / ISO items are "unsupported" | 7-Zip is missing; install it (setup does) and re-process the problem items |
| Items are "encrypted" | add the password to the password list and re-process problem items; the metadata records which password number worked |
| A phone extraction stops early with "limit" | raise *Max members per container* and *Max expanded per file* for mobile evidence |
| An action is refused with "read-only portable case" | the case is a portable (read-only) copy: open the original case to tag, bookmark or report |
| An action is refused with "Not available in the free Case Examiner" | that function needs Case Processor (full edition) |
| Search results and counts keep growing; orange banner | two-phase processing: phase 2 (OCR, full text, speech-to-text, translation) is still running |
| Times look shifted | check *View › Timestamps* (UTC / local / case zone) and the evidence time zone of device-local records (*Time zones…*) |
| Integrity panel: "grew since the last manifest update" | bytes appended to a pack after the last manifest update - informational, not an error |
| Integrity panel shows a break | stop work on the case until the cause is established and documented (draft SOP §5) |
| Processing is slow | add a Defender exclusion for the case folder; use an SSD; check the per-stage profile in the job result; consider two-phase processing |
| Where are reports and exports? | in `<case>\exports\`; each file's SHA-256 is in the audit log |
| Does the tool need the internet? | no, except for installation, automatic updates (optional) and downloading optional models once |
| Is the Section 63 certificate ready to sign? | no - it is a draft template; the statutory wording must be inserted and legally reviewed, and the signers complete every blank |
| Can a machine translation or AI summary be quoted as evidence? | no - both are derived aids; quote the original and verify against it |
