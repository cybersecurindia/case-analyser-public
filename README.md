# Arcanix MIRA

Forensic indexing and examination for law enforcement. Two Windows desktop apps:
**MIRA Process** (create cases, acquire and add evidence, process) and **MIRA Examine** (free reader
edition: review, report). Evidence — logical folders, forensic disk images, mobile extractions and backups —
is processed into a **self-contained case** (natives + text + index + audit hash chain in one folder) and
examined offline.

**Full documentation:** [docs/manual/Arcanix_MIRA_Documentation.pdf](docs/manual/Arcanix_MIRA_Documentation.pdf)
(rebuild with `.venv/bin/python docs/manual/build_manual.py`). Per-feature method, limits and validation
status: [docs/validation/](docs/validation/). Many features are validated on synthetic data only — see the
manual's Validation part before relying on a result in court.

**Name.** The product was called *Case Analyser* (apps *Case Processor* / *Case Examiner*) before it became
**Arcanix MIRA** (*Arcanix MIRA Process* / *Arcanix MIRA Examine*, company *Arcanix*). Technical names are kept for
compatibility: the Python package `analyser` (`python -m analyser`), `CaseProcessor.exe` / `CaseExaminer.exe`, the
install folders (`C:\CaseAnalyser`, `Program Files\Case Analyser`), the data folder `%LOCALAPPDATA%\CaseAnalyser`,
the *Case Analyser Auto-Update* task, the case folder format and the API. Existing installations rename their
shortcuts automatically on the next update (`windows/update.ps1`). Branding artwork: `tools/branding/make_branding.py`
→ `packaging/branding/`.

## Quick start

**Windows 10/11 — one line in PowerShell** (installs everything, creates MIRA Process / MIRA Examine shortcuts, enables automatic updates):
```powershell
irm https://raw.githubusercontent.com/cybersecurindia/case-analyser-public/main/windows/install.ps1 | iex
```
Details and manual steps: [docs/WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md).

**Linux/macOS:**
```bash
./setup.sh
./start.sh            # http://127.0.0.1:8765
```

**Demo data (fictional "Operation Silver Harbour")**
```bash
python -m analyser demo-data --out ./demo_data      # ~240 files, ~30 MB
```
Then in the UI: create a case → *Evidence & Jobs* → add each folder in `demo_data/` with its custodian.
Ingest password for the encrypted ledger: `Harbour2024!`. Full presenter walkthrough: [demo/DEMO_SCRIPT.md](demo/DEMO_SCRIPT.md).

**Command line**
```bash
python -m analyser create-case --workspace cases --name "My Case" --examiner "J. Smith"
python -m analyser ingest --workspace cases --case My-Case --path D:\Exports\Custodian1 --custodian "Custodian 1" --password secret
python -m analyser serve --workspace cases
```

## What it does

| Area | Capability |
|---|---|
| Ingest | Parallel workers; MD5/SHA-1/SHA-256; signature-based type detection (~80 types), extension-mismatch flag |
| Nesting | zip / 7z / RAR (v4/v5, multi-volume, encrypted) / tar / gz / bz2 / xz / zst / CAB / ISO …, PST & OST (folders, messages, attachments, contacts, calendar, recovered items), mbox (all variants, Thunderbird, Apple), OLM, eml/msg/emlx attachments, Office embedded objects — recursive, with depth / size / ratio guards (zip-bomb safe) and password lists |
| Self-contained case | Natives of every file and nested member copied into compressed, deduplicated, append-only packs; source can be disconnected after ingest; `Verify` re-hashes everything |
| OCR | Scanned and mixed PDFs, multipage TIFF, optional pictures/screenshots — Tesseract (English + Hindi), pip-only fallback engine |
| Text & metadata | PDF, Office (new + legacy), ODF, RTF, HTML, CSV, JSON, email, images (EXIF/GPS), video, audio, SQLite |
| Parsers | Chrome/Edge & Firefox history, WhatsApp (txt + msgstore.db), Telegram JSON, Android/iOS SMS, contacts (vcf), calendar (ics) |
| Search | Full-text (SQLite FTS5, BM25), phrases, prefix, NEAR, Boolean, field scopes, shortcuts (`ext:` `cat:` `from:` `after:` `size>` …), facets on every result |
| Analysis | Category tree, keyword lists (+ regex) with keyword × category matrix, entities (email, phone, URL, IP, IBAN✓, card✓, BTC✓, ETH), communications graph, timeline, email threading, exact + near-duplicate detection, language detection, auto-generated insights |
| Case work | Tags & notes, saved searches, audit log (chain of custody), HTML report, export with hash manifest |
| Disk images | E01/Ex01/raw/VMDK/VHD(X)/QCOW2/AD1/L01; MBR/GPT, LVM, md RAID, LDM, BitLocker, LUKS, VeraCrypt; NTFS, FAT/exFAT, ext2-4, HFS+, APFS (snapshots), F2FS; deleted files, metadata carving, file carving (~70 types), slack, raw sector search; imaging to E01/raw with verification |
| Mobile | UFDR, CLBX, UFD/UFDX, iTunes/Finder (incl. encrypted), ADB, Oxygen OFB/OFBX, Huawei HiSuite/KoBackup, Xiaomi .bak, GrayKey/Elcomsoft/ACQUIRE dumps; Android & iOS app decoders, App Finder for unknown apps, SQLite WAL/journal recovery |
| OS artifacts | Windows (registry, EVTX, LNK/Jump Lists, Prefetch, Amcache, SRUM, ShimCache, USB, tasks, remote access, credentials), macOS and Linux artifacts, media and document artifacts, browser caches |
| Review & court | Bulk tagging with undo, key evidence, findings, chronology, assisted review (TAR), redaction & productions, peer review, case diary, exhibit details annex, Section 63 draft, DSC signing, data export, portable cases |

## Layout

```
analyser/core     case folder, schema (case.db), content store (packs)
analyser/extract  type detection, text/metadata, entities, parsers, keywords, near-dup
analyser/ingest   walker, container expansion, worker pool, finalise (dedup/threads/near-dup/keywords)
analyser/api      FastAPI: search engine, analytics, jobs, export; serves the UI
web/              React + TypeScript UI (built into analyser/api/static)
demo/             fictional dataset generator + presenter script
docs/             ARCHITECTURE.md, API.md, IMAGES.md, MOBILE.md, manual/, validation/
```

Case folder (`cases/<name>.case/`): `case.db` (SQLite: items, full-text index, artifacts, entities,
tags, audit), `store/pack-*.dat` (natives, zstd), `exports/`, `manifest.json`.

## Development

```bash
. .venv/bin/activate && pytest -q              # backend tests
cd web && npm install && npm run dev            # UI dev server (proxies /api to :8765)
cd web && npm run build                         # builds into analyser/api/static
```
