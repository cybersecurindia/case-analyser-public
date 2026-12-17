# Case Analyser

Index **pre-extracted logical folders** (mailbox exports, user folders, phone-extraction outputs,
chat exports, USB copies) into a **self-contained case**, then examine it: keyword search,
category analysis, nested archives, entities, communications graph, timeline, tagging, reports.

> Demo build. Forensic images, file-system parsing and carving are intentionally out of scope.

## Quick start

**Windows 10/11:** double-click `setup.bat` once, then `start.bat` to run. The analyser opens at <http://127.0.0.1:8765>.
`setup.bat` installs anything missing via winget — Python 3.12, Tesseract OCR (scanned PDFs), 7-Zip (RAR/CAB/ISO) —
then the Python libraries (incl. libpff for PST/OST) and English + Hindi OCR language data, and prints a capability check.
See [docs/WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md) for the manual steps.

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

## Layout

```
analyser/core     case folder, schema (case.db), content store (packs)
analyser/extract  type detection, text/metadata, entities, parsers, keywords, near-dup
analyser/ingest   walker, container expansion, worker pool, finalise (dedup/threads/near-dup/keywords)
analyser/api      FastAPI: search engine, analytics, jobs, export; serves the UI
web/              React + TypeScript UI (built into analyser/api/static)
demo/             fictional dataset generator + presenter script
docs/             ARCHITECTURE.md, API.md
```

Case folder (`cases/<name>.case/`): `case.db` (SQLite: items, full-text index, artifacts, entities,
tags, audit), `store/pack-*.dat` (natives, zstd), `exports/`, `manifest.json`.

## Development

```bash
. .venv/bin/activate && pytest -q              # backend tests
cd web && npm install && npm run dev            # UI dev server (proxies /api to :8765)
cd web && npm run build                         # builds into analyser/api/static
```
