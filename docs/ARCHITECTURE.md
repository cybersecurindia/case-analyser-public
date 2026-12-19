# Case Analyser — architecture & module contracts

Forensic tool for law-enforcement analysts: ingest logical folders, forensic disk images and mobile
extractions, expand everything nested inside them, build a **self-contained case** (natives + text +
index + audit hash chain in one folder), then examine it. Disk images, file systems, carving and
acquisition are covered in [IMAGES.md](IMAGES.md); mobile containers and decoders in [MOBILE.md](MOBILE.md);
the complete feature reference is the manual ([manual/](manual/)). Feature modules live in
`analyser/features/` (auto-mounted routers + finalise hooks, listed in `KNOWN`).

## Runtime

* Python 3.11+ (cross-platform; must run on Windows 10/11 — use `os.path`, no POSIX-only calls,
  no native DLL dependencies that lack Windows wheels).
* Single command: `python -m analyser serve --workspace ./cases` → FastAPI on
  `http://127.0.0.1:8765` serving API at `/api/*` and the built React UI at `/`.
* Ingest runs in a **separate process** (`python -m analyser ingest-job --case <path> --job <id>`)
  so the UI stays responsive; it uses a worker pool (all cores).

## Case folder (self-contained — source can be disconnected after ingest)

```
<workspace>/<slug>.case/
  case.db        SQLite WAL — analyser/core/schema.sql (THE data contract)
  store/         CAS packs: natives of every file and every nested member, thumbnails
  exports/       export outputs
  manifest.json  tool version, evidence manifest hashes, pack sizes
```

* `analyser/core/case.py` — `Case.create/open`, `case.db`, `case.cas`, `audit()`, `job_create/job_update`, `write_manifest()`, `list_cases()`.
* `analyser/core/cas.py` — `CAS.put_bytes / put_file / read(sha, start, end) / iter_chunks / size / has / verify`.
  Chunked zstd → random access for hex view and HTTP Range.
* `analyser/core/categories.py` — category taxonomy, artifact types, entity types. Use these exact strings.

**Rule: single writer.** The ingest process is the only writer during ingest. Workers never touch the DB;
they return results to the parent, which batches inserts (commit every ~500 items) and appends to CAS.
API reads use separate connections (WAL allows concurrent reads). Short API writes (tags, keyword lists)
are fine (busy_timeout handles contention).

## Virtual paths, nesting, families

* `vpath` = `ev{evidence_id}:/` + path relative to evidence root, using `/`.
  Each container layer appends `!/` + member path: `ev1:/Mail/export.zip!/bob.mbox!/0001 Re- invoice.eml!/invoice.pdf`.
* Real folders are items with `is_dir=1`, `category='Folder'`. Each evidence has a root item: `vpath='ev{id}:/'`, `name=label`, `parent_id NULL`.
* Container items (`is_container=1`): archives (zip, 7z, rar*, tar, tgz, gz, bz2, xz), mail stores (mbox, pst*), emails with attachments (eml, msg),
  Office documents with embedded objects (only `*/embeddings/*` parts). RAR via `rarfile` + 7-Zip/UnRAR/unar; PST/OST via `libpff-python` (fallback `readpst`); CAB/ISO/WIM/… via the 7-Zip CLI (`analyser/ingest/archivetools.py`). Missing tool → status `unsupported` with a hint, never skipped.
  Office files are NOT treated as archives otherwise.
* `archive_depth` = number of `!/` in vpath.
* **family_id**: the top-most non-container item in the chain that is an email or a loose document.
  Email → family_id = its own id; its attachments (and anything nested inside them) → email's id.
  A file inside an archive (not inside an email) → its own id. Folders/archives/mail stores → NULL.
* Guards (ingest options): `max_depth` (default 12), `max_members` per container (default 100000),
  `max_expand_bytes` per top-level file (default 20 GiB), `max_ratio` (default 200:1 per member) → item status `limit`.
  Encrypted containers/documents: try `passwords` list; else status `encrypted`. Damaged: `corrupt`. Never skip silently.

## Modules and ownership

| Package | Owner | Responsibility |
|---|---|---|
| `analyser/core/` | lead | schema, case, CAS, categories (do not change without lead) |
| `analyser/extract/` | extract agent | type sniffing, text/metadata extraction, entities, keyword matcher, simhash, thumbnails, artifact parsers |
| `analyser/ingest/` | ingest agent | walk, hash, container expansion, worker pool, writing items/fts/artifacts/entities/comms, dedup, email threading, near-dup grouping, ingest CLI |
| `analyser/api/` | api agent | FastAPI app, search engine (FTS5 + facets), all endpoints in docs/API.md, keyword rescan/verify/export jobs, static UI serving, `serve` CLI |
| `web/` | ui agent | React + TypeScript + Vite analyser UI; `npm run build` outputs to `analyser/api/static/` |
| `demo/` | demo agent | fictional demo dataset generator + DEMO_SCRIPT.md |
| `analyser/__main__.py` | lead | CLI dispatcher |

### `analyser/extract` public interface (used by ingest and api)

```python
from analyser.extract import sniff, analyse, TypeInfo, Analysis, AnalyseOptions
from analyser.extract.keywords import Matcher
from analyser.extract.simhash import group_near_duplicates

sniff(head: bytes, name: str, opener: Callable[[], BinaryIO] | None = None) -> TypeInfo
#   head = first 64 KiB. opener() returns a fresh seekable binary stream of the whole object
#   (used e.g. to look inside a zip to tell DOCX/XLSX/PPTX/ODF/JAR/APK from a plain zip).
# TypeInfo(mime: str, category: str, ext: str  # detected canonical ext
#          , container: str | None  # 'zip'|'7z'|'rar'|'tar'|'gzip'|'bzip2'|'xz'|'mbox'|'pst'|'eml'|'msg'|'office'|None
#          , ext_mismatch: bool, encrypted: bool)

analyse(opener, name: str, size: int, ti: TypeInfo, opts: AnalyseOptions) -> Analysis
# Analysis fields:
#   text: str                 # extracted text, capped at opts.max_text_chars (default 5_000_000)
#   meta: dict                # JSON-able: title, author, created, modified, pages, sheets, exif{...}, headers...
#   doc_time: float | None    # best document date (email sent, EXIF DateTimeOriginal, doc created)
#   email: dict | None        # keys = columns of `emails` table except item_id/thread_id
#   artifacts: list[dict]     # {type, category, ts, title, data(dict), locator}
#   comms: list[dict]         # {channel, sender, recipient, ts, artifact_index: int|None}
#   entities: list[dict]      # {type, value(normalised), display, count}
#   thumb: bytes | None       # JPEG, max 256px
#   simhash: str | None       # 16 hex chars (only when text >= 200 chars)
#   lang: str | None          # ISO-ish code or script name
#   status: str | None; status_detail: str | None   # e.g. 'encrypted' for password PDF, 'corrupt'
# analyse() must never raise: on failure return Analysis with status='error'/'corrupt' and detail.
# Must be safe to run in a worker process (pure, picklable inputs/outputs).

Matcher(keywords: list[dict])  # dict: id, term, is_regex, case_sensitive
Matcher.scan(text: str) -> list[tuple[int, int, str]]   # (keyword_id, count, snippet≈160 chars around first hit)

group_near_duplicates(rows: list[tuple[int, str]], max_distance: int = 3) -> dict[int, int]
#   item_id -> group_id (group_id = smallest item_id in group); only items that have ≥1 near-dup
```

### `analyser/ingest` public interface (used by api and CLI)

```python
from analyser.ingest import add_evidence, run_job
add_evidence(case: Case, path: str, label: str, custodian: str | None, options: dict, actor: str | None) -> tuple[int, int]
#   inserts evidence row (status 'queued') + root item + jobs row (kind 'ingest', params {"evidence_id": id}); commits; returns (evidence_id, job_id)
run_job(case_path: str, job_id: int) -> None
#   runs the ingest; updates jobs.phase/done/total/message/status; evidence.status; audit 'ingest.done'
#   phases: 'scan' → 'process' → 'finalise' (dedup, email threads, near-dups, keyword lists) → 'done'
```

Ingest options (all optional): `expand_archives` (true), `store_natives` (true; false = index-only: natives of
real files are not copied, content is read from the source path when available), `max_depth`, `max_members`,
`max_expand_bytes`, `max_ratio`, `passwords` (list), `workers` (default cpu_count), `extract_entities` (true),
`thumbnails` (true), `skip_hashsets` (reserved).
OCR options (analyser/extract/ocr.py; passed through to `AnalyseOptions`): `ocr` (true — scanned PDF pages
with < 25 text-layer chars + images, image-only PDFs, multipage/bilevel TIFF scans), `ocr_images` (false — pictures
that look like screenshots/scans), `ocr_max_pages` (200 per document), `ocr_timeout` (60 s per page), `ocr_langs`
("eng+hin", filtered to installed Tesseract packs), `ocr_engine` ("auto" | "tesseract" | "rapidocr").
Engines: Tesseract CLI (PATH, `C:\Program Files\Tesseract-OCR`, `tools/Tesseract-OCR/`, env `ANALYSER_TESSERACT`;
`OMP_THREAD_LIMIT=1`), fallback RapidOCR (pip `rapidocr onnxruntime`, models in wheel, eng/chi only).
Results: `meta.ocr = {engine, engine_version, langs, pages_ocr, avg_confidence, secs, source?}`; scanned without engine →
`meta.no_text_layer` + `meta.ocr_unavailable`. Capability report: `GET /api/system`; search: `has:ocr`, `is:scanned`, `is:needs_ocr`.
Mobile options: `mobile_apps` (null = every mobile app decoder; a list = only those decoder names, from
`GET /api/process/mobile-decoders`; audited as `ingest.mobile_decoders_limited`, printed as "Decoders limited to: …" in
the processing and exception reports). Finalise-step options: `transcribe` (false; offline speech-to-text,
analyser/features/transcripts.py) and `translate` (false; offline translation, analyser/features/translations.py).
Per item the worker passes `AnalyseOptions.logical_path` (vpath without `evN:`) and `AnalyseOptions.sidecars` (SQLite
`-wal` / `-journal` siblings, analyser/extract/sqlite_sidecars.py; docs/validation/mobile-plumbing.md).

## Search

SQLite FTS5 (`fts_items`, `fts_artifacts`) with bm25 ranking and built-in `snippet()`/`highlight()`.
The API translates the user query language (docs/API.md §Query language) into FTS5 MATCH + SQL filters,
and computes facets with SQL over the matching id set.
