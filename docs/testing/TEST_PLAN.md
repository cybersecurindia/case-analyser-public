# Arcanix MIRA — Test & Validation Plan (v1.0 release)

**Purpose.** Establish, with documented evidence, that Arcanix MIRA produces correct, complete and reproducible
results on **real** evidence — not only on the synthetic data the automated test suite uses — so that results can be
relied on in court and the product can be offered to police cyber cells and forensic laboratories.

**Who performs it.** The Arcanix human test team and research team (roles in §3). Development fixes found defects;
the test team never fixes code it is testing.

**Duration.** 12 weeks of lab testing (Phases 0–4) followed by an 8–12 week field pilot (Phase 5). See §10.

**Standards this plan follows** (read the source documents; do not rely on summaries):
NIST CFTT test methodology (Computer Forensics Tool Testing), SWGDE best practices and "Establishing Confidence in
Digital Forensic Results by Error Mitigation Analysis", ISO/IEC 17025 (validation of methods in accredited labs),
ISO/IEC 27037 (identification, collection, acquisition, preservation), and the Bharatiya Sakshya Adhiniyam 2023 s.63
requirements for electronic records.

---

## 1. Principles

1. **Ground truth first.** Every test dataset the team creates has a written *ground-truth log*: what was done, on
   which device/account, at what time (with time zone), and what the tool is expected to find. A result is only
   "correct" if it matches the log.
2. **Compare against reference tools.** Where the lab has licences (Magnet AXIOM, Cellebrite PA/Reader, Oxygen,
   X-Ways, FTK/FTK Imager, OSForensics, Autopsy), every dataset is also processed with at least one of them. Differences
   are investigated: either MIRA is wrong, the reference tool is wrong, or both are defensible — each case is recorded.
3. **No real personal data.** Use test phones, test SIMs and test accounts created for testing; never seized evidence
   or anyone's real data. Public reference datasets are used under their licences. Anything shared with development is
   sanitised.
4. **Reproducibility.** Every run records the MIRA version and commit (shown in the About screen and every report),
   machine, OS, options and hashes of inputs. A test is repeated by a second tester for all court-critical functions.
5. **Independence.** The person who designs a dataset is not the only person who evaluates results on it.
6. **Everything is evidence.** Test records are retained as if they were case files: dated, signed, hashed.

---

## 2. Scope

### In scope (v1.0)
| Area | Functions |
|---|---|
| Installation & update | installer, first run, auto-update, channels, pinning, offline install, uninstall, upgrade with existing cases |
| Acquisition | MIRA Capture imaging (E01/raw/logical), verification, bad sectors, write-blocker use |
| Evidence intake | folders, disk images (E01/Ex01/raw/VMDK/VHD(X)/QCOW2/AD1/L01), mobile extractions (UFDR, CLBX, UFD/UFDX, iTunes/Finder incl. encrypted, ADB, Oxygen OFB/OFBX, Huawei, Xiaomi .bak, GrayKey/Elcomsoft/ACQUIRE), RAID/LVM/VeraCrypt |
| File systems & recovery | NTFS, FAT/exFAT, ext2-4, HFS+, APFS (+snapshots), F2FS; deleted files & overwrite status; metadata carving; file carving; slack; raw sector search |
| Processing | hashing, signature analysis, text extraction, OCR (English/Hindi), archives & mail stores, deduplication, entities, transcription, translation, two-phase processing |
| Artifacts | Windows/macOS/Linux artifacts, browser history & caches, media & document artifacts, credentials & encryption, threat/IOC |
| Mobile decoding | Android & iOS system data and app decoders (WhatsApp, Telegram, Signal, Instagram, Messenger, Truecaller, Gmail, Maps, PhonePe/GPay/Paytm, bank SMS…), App Finder, SQLite WAL/journal recovery |
| Examination & review | search syntax, filters, timelines, conversations, maps, persons/co-location, provenance, tagging, key evidence, TAR, redaction, productions |
| Reporting & court | reports and annexes (incl. exhibit details), Section 63 draft, DSC signing & verification, data export, portable cases, audit chain & integrity verification |
| Non-functional | performance & scale, stability, security, usability, accessibility, Hindi/Indic display |

### Out of scope (v1.0)
Locked-phone acquisition (bypass), memory forensics, cloud collection, multi-user review, CDR/IPDR and bank-statement
analysis (paused features).

---

## 3. Team & roles

| Role | Count | Responsibilities |
|---|---|---|
| **Test lead** | 1 | owns this plan, schedule, coverage, sign-off of each phase, defect triage chair |
| **Forensic examiners (testers)** | 2–3 | run test cases, compare with reference tools, record results, second-tester verification |
| **Research engineers** | 2 | build datasets & ground truth, reverse-engineer formats where results differ, maintain test-device lab, write data-population scripts |
| **QA automation engineer** | 1 | regression runs (automated suites + DFTT/CFReDS harness), performance runs, installer matrix on VMs |
| **Security reviewer** (internal or contracted) | 1 (part-time) | code & dependency review, local-server security, tamper tests of audit chain |
| **Legal / court reviewer** | 1 (part-time) | Section 63 workflow, certificate wording, report language, admissibility checklist |
| **Independent senior examiner** | 1 (part-time) | reviews final validation report; signs as independent verifier |
| **Development liaison** | — | receives defect reports, fixes, provides builds (Claude-assisted development) |

Minimum viable team if resources are limited: 1 test lead + 2 examiners + 1 research engineer; extend phases by ~50 %.

---

## 4. Test lab

### 4.1 Hardware
| Item | Qty | Notes |
|---|---|---|
| Examiner workstations, Windows 11 (16–64 GB RAM, NVMe) | 3 | one low-spec (8 GB / 4 cores) for minimum-requirement tests |
| Windows 10 workstation | 1 | supported-OS coverage |
| NVIDIA GPU workstation | 1 | GPU acceleration tests (transcription/translation) |
| Hardware write-blockers (USB + SATA/NVMe) | 2 | acquisition tests; record make/model/firmware |
| Source drives: HDD, SSD (SATA), NVMe, USB sticks, SD cards, a deliberately failing HDD | ~10 | acquisition & bad-sector tests |
| Mac (Intel or Apple silicon) | 1 | macOS artifact datasets, iTunes/Finder backups |
| Linux box/VM | 1 | Linux artifact datasets |
| NAS or 3–4 spare drives | 1 set | RAID/LVM datasets |
| Isolated network / Faraday bag | 1 | phone preparation, prevents remote wipe/updates during tests |

### 4.2 Test phones (no personal data; new test SIMs and accounts)
| Group | Suggested devices (mix of chipsets & OS versions) |
|---|---|
| Android – mass market India | Xiaomi/Redmi (MediaTek + Qualcomm), Samsung (Exynos + Qualcomm), Vivo, Oppo, Realme, OnePlus, Motorola |
| Android – older / special | Huawei/Honor (HiSuite/KoBackup), one rooted device, Android 10 / 12 / 13 / 14 / 15 |
| iPhone | one A11 or older (iPhone 8/X), one recent (iOS 17/18), one mid (iOS 15/16) |
| Optional | a feature phone, a tablet, a smartwatch paired to a test phone |

Target: **≥ 12 Android + ≥ 3 iPhone** by end of Phase 2.

### 4.3 Reference tools available in the lab
List the exact versions on every result sheet. The test team's laptop already has AXIOM, Oxygen, FTK Imager and
OSForensics; add Autopsy (free) and, where possible, Cellebrite Reader/PA and X-Ways.

### 4.4 Public reference datasets (download on lab machines; respect each licence)
| Dataset | Use |
|---|---|
| DFTT (12 images) | file systems, keyword, undelete, carving — harness already supports it |
| NIST CFReDS (Hacking Case, Data Leakage, Deleted File Recovery, String Search, File Carving, etc.) | Windows forensics with published answers |
| DFRWS 2006/2007 carving challenges | carving accuracy |
| Josh Hickman Android/iOS reference images | mobile decoding with documented activity |
| Digital Corpora (M57-Patents, NPS disk images, Nitroba) | scenario-based Windows/network cases |
| Magnet / other public CTF images | broad artifact coverage with community write-ups |

Answer keys must be transcribed into `validation/reference/datasets/*.yaml` by one person and reviewed by a second
(`docs/validation/reference-datasets.md` explains how).

---

## 5. Building datasets with ground truth

### 5.1 Scenario scripts
Each dataset is built from a written scenario (template: `docs/testing/templates/scenario_template.md`). Example
scenarios to build first:

| ID | Scenario | Platforms |
|---|---|---|
| SC-01 | UPI fraud: victim and accused phones exchange WhatsApp/Telegram messages, UPI payments (PhonePe/GPay/Paytm), bank SMS, calls, shared screenshots | 2 Android (different brands) |
| SC-02 | Document leak: employee copies files to USB, emails them via Gmail web, deletes originals, runs CCleaner | Windows 11 laptop |
| SC-03 | Harassment: Instagram/Snapchat DMs, deleted messages, photos with GPS, Truecaller lookups | Android + iPhone |
| SC-04 | Narcotics: Hinglish chats, voice notes (Hindi), location sharing, cash photos | Android (Xiaomi) |
| SC-05 | Insider + anti-forensics: VeraCrypt container, BitLocker USB, Tor browsing, SDelete, timestomping | Windows 10 |
| SC-06 | Mac user: Safari, Messages, AirDrop, Notes, Quick Look, FSEvents | macOS |
| SC-07 | Linux server intrusion: SSH logins, sudo, cron persistence, journal entries | Linux VM |
| SC-08 | RAID/LVM NAS with deleted files | Linux mdadm + LVM |
| SC-09 | Multi-device person correlation: same person across 2 phones + laptop (numbers, UPI ID, e-mail) | mixed |
| SC-10 | Large-scale: 1 TB disk + 2 full phone extractions | performance |

### 5.2 Ground-truth log
For every action: date/time **with time zone**, device, app, account, action, content (exact text), expected artifact
and where it should appear. Template: `docs/testing/templates/ground_truth_log.csv`. Photograph the device screen for
key actions. Keep the log under version control in the lab (not in the public repository).

### 5.3 Acquisition of the test devices
For each phone, acquire with every method the lab has, so the same activity is tested through several containers:
UFED (UFDR + CLBX/UFD where possible), Oxygen (OFB/OFBX), Magnet ACQUIRE / AXIOM, iTunes/Finder backup
(encrypted and unencrypted), ADB backup, vendor backups (HiSuite, Xiaomi), rooted full file system. Record tool
versions and hashes of every output.

For computers: image with MIRA Capture **and** FTK Imager behind a write-blocker; compare hashes (§6.1).

---

## 6. Test catalogue

Test-case IDs: `<AREA>-<SUB>-<NNN>`. Template: `docs/testing/templates/test_case_template.md`. Priority:
**P1** court-critical (must pass for v1.0), **P2** important, **P3** nice to have.

### 6.1 Acquisition (ACQ) — P1
| ID | Test | Pass criterion |
|---|---|---|
| ACQ-HASH-001 | Image same USB stick/SSD with MIRA Capture and FTK Imager behind a write-blocker | identical MD5/SHA-1/SHA-256 of the acquired media |
| ACQ-E01-002 | Open MIRA-made E01 in FTK Imager, X-Ways/EnCase (if available), Autopsy, ewfverify | opens, verifies, metadata visible |
| ACQ-RO-003 | Hash the source before and after acquisition (write-blocked and, in a sacrificial test, not write-blocked) | source unchanged |
| ACQ-BAD-004 | Image a failing drive | completes; bad sectors listed; image hash reproducible except listed ranges |
| ACQ-SIZE-005 | > 2 TB disk, 4Kn disk | correct size and sector size |
| ACQ-SPLIT-006 | Segment sizes, FAT32 destination | segments correct; FAT32 4 GB limit handled |
| ACQ-CANCEL-007 | Cancel mid-way, power loss simulation | no misleading partial "verified" output; log explains |

### 6.2 Installation & update (INS) — P1/P2
Clean install on Windows 10/11 (standard user, no admin), upgrade with existing cases, auto-update every 15 min, stable
channel (tag only), pinned.txt, offline bundle, uninstall keeps cases, shortcuts renamed by updater, splash shows,
no UAC prompt at start, antivirus false positives (Defender + 2 common AV products), code signature shown.

### 6.3 Evidence intake (INT) — P1
Each supported container type opened from the wizard (folder, file, backup folder), detection by content (rename
extensions), password-protected variants (correct, wrong, missing password), damaged/truncated containers, UFD with
missing segment, acquisition hashes recorded and re-verified by Integrity check.

### 6.4 File systems & recovery (FS) — P1
Per file system: full tree vs reference tool (count of files/dirs, paths, sizes, MACB times incl. $FN on NTFS),
deleted files with recoverable/partial/overwritten status checked against ground truth, metadata carving recovers
names/times, slack and unallocated contents, ADS, compressed/EFS files, shadow copies, APFS snapshots, F2FS from real
Android userdata. **Metric:** precision/recall of deleted-file recovery and hash match rate.

### 6.5 Carving (CRV) — P1/P2
DFRWS 2006/2007, DFTT #11/#12, plus lab images with known planted files (contiguous, fragmented, partially
overwritten). **Metrics per type:** recovered / planted, byte-identical rate, false positives per GB, partial-vs-complete
labelling correctness.

### 6.6 Processing (PRC) — P1/P2
Hashes vs `certutil`/`sha256sum` on 1,000 random files; signature analysis vs `file`/TrID on renamed files; text
extraction vs source applications on 200 documents (Office, PDF, RTF, ODF, iWork, HWP); OCR accuracy (English, Hindi)
on a 100-page scanned set with known text (character error rate); archive/mail store expansion counts vs native apps
(Outlook, Thunderbird); deduplication counts; entity extraction precision/recall on an annotated sample (Indian phone
numbers, PAN, Aadhaar-like, UPI IDs, IFSC, vehicle numbers); transcription word error rate (English, Hindi voice notes);
translation adequacy rated by two Hindi/Bengali/Urdu speakers.

### 6.7 Artifacts (ART) — P1/P2
For SC-02/05/06/07 datasets: every ground-truth action must be found in the right artifact with the right time.
Check per artifact family: USB history, LNK/Jump Lists, ShellBags, Prefetch/Amcache/ShimCache, SRUM, EVTX, browser
history/downloads/cache, Office MRU & unsaved files, Sticky Notes, Notepad unsaved tabs, credentials (decryption only
with the known test password), anti-forensics tool detection, macOS unified logs/FSEvents/Quick Look, Linux journal/auth.
Compare with AXIOM/Autopsy results.

### 6.8 Mobile decoding (MOB) — P1
For SC-01/03/04/09: per app and per container type, compare against ground truth and reference tools:
| Metric | Target for P1 apps* |
|---|---|
| Messages found / sent in scenario | ≥ 99 % |
| Message text exact match | 100 % of found |
| Sender/recipient/direction correct | 100 % of found |
| Timestamp correct (UTC, ±1 s) | 100 % of found |
| Deleted messages recovered (where reference tool recovers them) | report; no target |
| Attachments linked correctly | ≥ 98 % |
| False records (not in ground truth) | 0 |

*P1 apps: WhatsApp, WhatsApp Business, SMS/MMS, call log, contacts, Telegram, Instagram, PhonePe, Google Pay, Paytm,
bank SMS parsing, Chrome, Gmail app, Google Maps, iOS iMessage/Photos/locations. Other apps P2. App Finder: measure
how many unsupported-app tables it proposes correctly and how many false proposals per extraction.

### 6.9 Examination, review & reporting (EXR) — P1/P2
Search syntax (Boolean, phrase, proximity, wildcards, regex, fuzzy, Hindi), filters/facets counts vs SQL, timelines
(time zones and DST — use DFTT #5 and own data), co-location results checked by hand, provenance chains vs ground truth,
tagging/undo/exclusive groups, key evidence package re-hash, TAR elusion statistics recomputed independently,
redaction burn-in (text truly removed: test with text extraction of the produced PDF), productions (Bates, load files
opened in Relativity/Intella if available), data export (folder tree, hashes, timestamps on Windows), reports (every
number traceable), portable case opens on another PC with the free Examine edition and is read-only.

### 6.10 Court & integrity (CRT) — P1
Audit hash chain: tamper with the case database deliberately → Integrity check detects it. Re-verification after
moving a case between PCs. Section 63 draft fields vs exhibit details. DSC signing with real ePass2003/ProxKey/mToken
tokens; signature verified in Adobe Acrobat with the CCA India root. Exhibit-details report vs physical label of the
drive (model/serial). Deterministic outputs: same case + same generation time → identical report hashes.

### 6.11 Non-functional (NFR)
| ID | Test | Target |
|---|---|---|
| NFR-PERF-001 | Process 500 GB image (user_first profile) | record time; ≤ reference tool × 1.5 |
| NFR-PERF-002 | Full phone extraction 128 GB | record time and memory |
| NFR-SCALE-003 | Case with 5 M items: search latency | p95 < 2 s |
| NFR-STAB-004 | 48 h continuous processing of mixed evidence | no crash; resume after forced kill |
| NFR-LOW-005 | 8 GB RAM / 4-core machine | completes, no out-of-memory |
| NFR-SEC-006 | Local server: reachable only on localhost; no CSRF from a browser page; path traversal attempts | blocked |
| NFR-SEC-007 | Malicious evidence (zip bomb, crafted SQLite/PDF/PST, huge EXIF) | no crash, no code execution, bounded resources |
| NFR-SEC-008 | Dependency vulnerability scan, SBOM | no unaddressed critical CVE |
| NFR-UX-009 | 5 examiners new to MIRA complete 10 standard tasks | ≥ 80 % unaided; issues logged |
| NFR-I18N-010 | Hindi/Bengali/Tamil text display, search and reports | correct rendering and matching |

---

## 7. Comparison method (MIRA vs reference tools)

For each dataset × function, fill `docs/testing/templates/comparison_matrix.csv`:
ground truth | MIRA result | reference tool A | reference tool B | verdict (MIRA correct / MIRA wrong / reference wrong /
both defensible) | explanation | evidence (screenshot/export hash).
"Reference wrong" verdicts need a second examiner's agreement and a byte-level explanation (hex offsets).

---

## 8. Defect management

| Severity | Definition | Release rule |
|---|---|---|
| **S1 – Critical** | wrong evidential result presented as correct (wrong time, wrong sender, wrong hash, missing data without warning, altered evidence), data loss, audit chain bypass | must be fixed; v1.0 blocked |
| **S2 – Major** | function fails with a clear error, or result incomplete but flagged | fix or document as a known limitation in the manual |
| **S3 – Minor** | cosmetic, usability, performance outside target | backlog |

Every defect report (template `docs/testing/templates/defect_report.md`) includes: build/commit, steps, expected vs
actual, ground-truth reference, **sanitised** sample file or a reproduction recipe, screenshots, severity. Development
returns a fixed build; the tester re-runs the case **and** the regression suite. Track in one register (GitHub issues
on a private repository or a spreadsheet).

---

## 9. Regression & automation

- Every build: automated suite (`pytest`), UI checks, `tools/validate.py` (demo, corpus, determinism, integrity, images)
  and `tools/validate_reference.py --dataset all` on the lab's reference images — QA automation engineer publishes
  results.
- Every defect fixed adds a regression test (synthetic reproduction) to the automated suite.
- Weekly: re-run the full lab dataset set and compare totals with the previous week (any unexplained change = defect).

---

## 10. Phases & schedule

| Phase | Weeks | Goals | Exit criteria |
|---|---|---|---|
| **0 – Setup** | 1–2 | lab hardware, phones, accounts, reference tools, defect register, templates, read standards | lab inventory signed; 3 scenarios written |
| **1 – Installation, acquisition, intake** | 2–4 | §6.1–6.3 | all P1 ACQ/INS/INT pass or S1 fixed |
| **2 – Computers & file systems** | 3–7 | build SC-02/05/06/07/08; §6.4–6.7; CFReDS/DFTT/DFRWS | P1 FS/CRV/ART metrics recorded; no open S1 |
| **3 – Mobile** | 4–9 | build SC-01/03/04/09 on ≥ 12 devices; §6.8 | P1 app metrics meet targets or limits documented |
| **4 – Review, court, non-functional** | 8–12 | §6.9–6.11, security review, usability study | no open S1; S2 documented; performance recorded |
| **5 – Field pilot** | 13–24 | 2–3 cyber cells / FSL; closed cases processed in parallel with their current tools; weekly feedback | pilot report; agreement rate with current tools; examiner satisfaction |
| **Release** | after 5 | final validation report signed by test lead + independent senior examiner + legal reviewer | v1.0 tag |

---

## 11. Deliverables

1. Lab inventory and tool-version register.
2. Scenario documents + ground-truth logs (kept in the lab, not public).
3. Executed test cases with results and evidence (per area).
4. Comparison matrices per dataset.
5. Defect register with resolution history.
6. Per-feature validation reports (update `docs/validation/*.md` "not verified" sections with real-data results).
7. Performance and security reports.
8. Pilot report.
9. **Final Validation Report** for v1.0 (signed), suitable to hand to a court or an accreditation assessor, plus an
   updated manual listing validated scope and known limitations.

---

## 12. Weekly rhythm

| Day | Activity |
|---|---|
| Monday | triage new defects (test lead + dev liaison); plan the week |
| Tue–Thu | execution; research engineers build next datasets |
| Friday | regression results review; metrics dashboard; phase progress; risks |

---

## 13. Risks

| Risk | Mitigation |
|---|---|
| Not enough test devices / brands | prioritise top-5 Indian brands by market share; borrow/buy refurbished |
| Reference tool licences missing | use free tools (Autopsy, ALEAPP/iLEAPP, Cellebrite Reader) and published answer keys |
| App updates change formats mid-test | record app versions; re-test after updates; keep old APK/IPA versions |
| Testers unconsciously validate expected results | blind evaluation: evaluator sees ground truth only after recording results |
| Real personal data leaks into test sets | test accounts only; sanitisation review before anything leaves the lab |
| Too many S1 defects | stop the phase, fix, re-run; do not ship with open S1 |
