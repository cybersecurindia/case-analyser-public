# Desktop applications — contract

Two Windows desktop applications share one engine (analyser/*) and one installer:

| App | Exe | Purpose |
|---|---|---|
| **Case Processor** | `CaseProcessor.exe` | create cases anywhere on disk, add evidence folders (native folder picker), choose processing options, run/monitor/cancel processing, then "Open in Case Examiner" |
| **Case Examiner** | `CaseExaminer.exe` | open a case (`.case` folder / double-click `case.db` / file association), full analysis UI. Read-only w.r.t. evidence (tags, notes, keyword lists, exports still allowed) |

Both are real desktop windows (pywebview → Microsoft Edge WebView2 on Windows; GTK/Qt on Linux for dev).
No browser, no visible console, no fixed port.

## Runtime architecture (owned by the shell agent)

* `analyser/desktop/common.py` — start the existing FastAPI app (`analyser.api.app.create_app`) in a background
  thread with uvicorn on `127.0.0.1:<random free port>`; per-launch random token. The first window URL is
  `http://127.0.0.1:<port>/__auth?t=<token>&next=/process/` (or `/examine/...`); the server sets an HttpOnly
  SameSite=Strict cookie and redirects. Middleware rejects `/api/*` requests without the cookie or header
  `X-App-Token` (only when the app is started in desktop mode — `analyser serve` stays open for dev).
* Workspace (default case location, recent list, settings, logs): `%LOCALAPPDATA%\CaseAnalyser\` on Windows,
  `~/.local/share/CaseAnalyser/` elsewhere. Default new-case parent folder: `%USERPROFILE%\Documents\Cases`.
* `analyser/desktop/processor.py` / `examiner.py` — entry points; `python -m analyser.desktop.processor`,
  `python -m analyser.desktop.examiner [case_path]`. Single instance per app (second launch with a case path
  forwards it to the running Examiner, which opens it).
* Frozen (PyInstaller) builds: `analyser/runtime.py` provides `ingest_command(case_path, job_id) -> list[str]`
  (frozen: `[sys.executable, "--ingest-job", case_path, str(job_id)]`; source: `[sys.executable, "-m", "analyser",
  "ingest-job", ...]`), `multiprocessing.freeze_support()`, and bundled tool discovery
  (`<app>/tools/Tesseract-OCR`, `<app>/tools/7-Zip`, tessdata eng+hin) by setting `ANALYSER_TESSERACT`, `ANALYSER_7Z`,
  `TESSDATA_PREFIX` at startup.
* Packaging: `packaging/` — PyInstaller spec (onedir, both exes sharing one folder), Inno Setup script
  (Start-menu shortcuts, desktop icons optional, `.case` folder association via `case.db` + "Open with Case Examiner"
  context menu on folders ending in `.case`, uninstaller), and `build.bat` that builds everything on a Windows
  machine (installs PyInstaller + Inno Setup via winget if missing, downloads portable Tesseract/7-Zip if not
  present). Output: `dist\CaseAnalyser-Setup-<version>.exe`.

## JS bridge (`window.pywebview.api`, all async, return JSON-able values)

```ts
pick_folder(title?: string, initial?: string): Promise<string | null>
pick_case(): Promise<string | null>                  // choose a .case folder (or its case.db)
save_file(default_name: string, filter?: string): Promise<string | null>   // returns chosen destination path
copy_file(src: string, dst: string): Promise<boolean>
reveal(path: string): Promise<void>                  // open Explorer with the file selected
open_examiner(case_path: string): Promise<void>      // launch/forward to Case Examiner
open_processor(case_path?: string): Promise<void>
recent_cases(): Promise<{path: string, name: string, opened_at: string}[]>
add_recent(path: string): Promise<void>
app_info(): Promise<{app: 'processor'|'examiner', version: string, data_dir: string, default_case_dir: string, initial_case?: string|null}>
set_title(title: string): Promise<void>
```
The web UI MUST feature-detect (`window.pywebview?.api`, wait for the `pywebviewready` event) and fall back to
plain text inputs / normal downloads when running in a browser (`analyser serve` dev mode).

## Backend endpoints for desktop (already implemented by the lead)

* `POST /api/cases` accepts `location` (parent folder) → case created there and registered; response has `path`.
* `POST /api/cases/open {path}` registers an existing case folder anywhere → `CaseSummary` with `id`, `path`.
* `GET /api/cases` includes registered cases; every summary has `path`.

## Web UI structure (multi-page Vite build into analyser/api/static/)

* `web/examine.html` → `src/examine/main.tsx` (the existing analyser UI) served at `/examine/`.
* `web/process.html` → `src/process/main.tsx` (new) served at `/process/`.
* Shared code stays in `src/api`, `src/components`, `src/lib` etc.
* Server: `/examine/*` and `/process/*` SPA fallbacks; `/` → small page linking both (dev only).
