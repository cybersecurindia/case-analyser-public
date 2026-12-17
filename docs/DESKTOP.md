# Desktop applications — contract

Two Windows desktop applications share one engine (analyser/*) and one installer:

| App | Exe | Purpose |
|---|---|---|
| **Case Processor** | `CaseProcessor.exe` | create cases anywhere on disk, add evidence folders (native folder picker), choose processing options, run/monitor/cancel processing, then "Open in Case Examiner" |
| **Case Examiner** | `CaseExaminer.exe` | open a case (`.case` folder / double-click `case.db` / file association), full analysis UI. Read-only w.r.t. evidence (tags, notes, keyword lists, exports still allowed) |

Both are real desktop windows (pywebview → Microsoft Edge WebView2 on Windows; GTK/Qt on Linux for dev).
No browser, no visible console, no fixed port.

## Runtime architecture (owned by the shell agent) — as implemented

* **Run from source:** `python -m analyser processor [CASE]`, `python -m analyser examiner [CASE]` (or
  `python -m analyser.desktop.processor|examiner [CASE]`, also via `runpy` from `windows\launch.pyw`).
  Options: `--debug` (dev tools, verbose log), `--gui qt|gtk|edgechromium`, Processor: `--demo-data [DIR]`.
  Linux dev backend: `pip install "pywebview[qt]"`.
* `analyser/desktop/common.py` — `Server`: `create_app(workspace, token=...)` served by uvicorn in a daemon thread on
  `127.0.0.1:<port>` (pre-bound socket; the port is remembered per app in `settings.json` so the web origin — and
  the UI's localStorage — stays stable; random free port if taken; `SO_EXCLUSIVEADDRUSE` on Windows). Per-launch
  token (`secrets.token_urlsafe`). First window URL `http://127.0.0.1:<port>/__auth?t=<token>&next=<page>`; the
  server sets the HttpOnly, SameSite=Strict cookie `ca_token_<port>` and 303-redirects (`next` must be a local path).
  `DesktopAuth` (pure ASGI middleware in `analyser/api/app.py`) returns 401 for `/api/*` without that cookie or the
  header `X-App-Token` — only when a token is given; `analyser serve` stays open. uvicorn runs with
  `log_config=None` (no console needed); `sys.stdout/stderr` are redirected to log files when they are `None`
  (pythonw / windowed exe). Window close → graceful stop (3 s), audit flush.
* **Workspace** (`analyser/runtime.py`): data dir `%LOCALAPPDATA%\CaseAnalyser\` (else `~/.local/share/CaseAnalyser/`,
  override `ANALYSER_DATA_DIR`) holding `settings.json` (window geometry, ports, last save folder), `recent.json`
  (20 cases), `logs\{processor,examiner,demo,console}.log`, `run\` (single-instance info), `webview\<app>\`
  (WebView2 profile), `tmp\open\` (natives opened in external apps, purged after a day). Server workspace = default
  case folder `Documents\Cases` (`ANALYSER_CASE_DIR`); recent cases elsewhere are registered at start-up (and their
  interrupted jobs recovered), so `GET /api/cases` lists them.
* **URLs the shell loads:** Examiner `/examine/` or `/examine/?case=<id>` (after `POST /api/cases/open`), Processor
  `/process/` or `/process/?case=<id>`. `?error=<text>` is appended when a case given on the command line cannot be
  opened. Pop-out windows: any local page path via `open_window`.
* **Single instance per app** (`analyser/desktop/instance.py`): named mutex `Local\CaseAnalyser.<app>` on Windows
  (`flock` elsewhere) + a token-protected loopback socket published in `run\<app>.json`. A second launch (Explorer
  verb, `open_examiner`, double-click) forwards `{cmd: "open", path}` and exits. The running Examiner calls
  `window.caseExaminer.openCase(path)` when the page defines it (state kept), otherwise registers the case and
  loads `/examine/?case=<id>`; the window is restored and brought to the front.
* **Window:** 1440×900 default (clamped to the screen), min 1100×700, size/position/maximised remembered (reset if
  the saved position is off every monitor); title `Case Examiner — <case name>` (`set_title(name)` adds the app
  prefix); text selection and zoom enabled; `ALLOW_DOWNLOADS` on (plain `<a download>` shows a Save dialog). An
  injected guard routes same-origin `target=_blank`/`window.open` links: `/api/...` → `open_external`, app pages →
  `open_window`, `blob:` → download (the system browser would have no session cookie).
* **Closing:** Case Processor asks before closing while jobs are queued/running ("processing continues in the
  background" — ingest processes are detached: new process group, `CREATE_NO_WINDOW`, breakaway from the parent's
  job object when allowed, output in `<case>\logs\ingest-<job>.log`); both apps warn when in-process tasks
  (export/verify/keyword rescan threads) would be interrupted. Closing the main window closes its pop-outs.
* **Frozen builds** (`analyser/runtime.py`): every entry point calls `runtime.boot()` first —
  `multiprocessing.freeze_support()` (worker-pool children `--multiprocessing-fork` exit there), `--ingest-job
  CASE JOB` (detached ingest; `ingest_command()` returns `[exe, "--ingest-job", case, job]` frozen,
  `[python, "-m", "analyser", "ingest-job", "--case", case, "--job", job]` from source), `--self-test [OUT.json]`
  (tools + a small ingest through the worker pool; used by build.bat). Bundled tools under `<app>\tools\`
  (`Tesseract-OCR\tesseract.exe` with `tessdata` eng+hin+osd, `7-Zip\7z.exe`+`7z.dll`) are exported as
  `ANALYSER_TESSERACT`, `TESSDATA_PREFIX`, `ANALYSER_7Z` (never overriding values the user set) and inherited by the
  ingest process and its workers. Windowed exes exit with `os._exit` after logging shutdown.
* **Packaging** (`packaging/`, `build.bat`):
  `case_analyser.spec` — one Analysis, two windowed EXEs (`CaseProcessor.exe`, `CaseExaminer.exe`, icons + version
  resources) in one onedir `CaseAnalyser\` (`_internal\` shared; UI, schema.sql, demo/ included; RapidOCR/numpy
  excluded). `installer.iss` (Inno Setup ≥ 6.3) — per-machine install to `Program Files\Case Analyser`, Start menu
  *Case Processor*, *Case Examiner*, *Generate demo data* (`CaseProcessor.exe --demo-data` →
  `Documents\CaseAnalyser Demo`), optional desktop icons, WebView2 runtime bootstrapper when missing, `AppMutex`
  (apps and running ingest jobs block upgrades), clean `_internal` on upgrade, App Paths. Explorer integration
  (Windows cannot associate folders by name suffix, and `case.db` is not an extension): **"Open in Case Examiner"**
  on every folder (a `*.case` folder or a folder holding exactly one), on the background of an opened folder, and
  as an extra verb on `.db` files (the default `.db` handler is untouched) + *Open with* entry. Inside the apps:
  File › Open case… (`pick_case`) and the recent list. The uninstaller never touches cases or the data dir.
  `build.bat [/noui] [/noinstaller] [/clean]` → `dist\CaseAnalyser-Setup-<version>.exe` and
  `dist\CaseAnalyser-Portable-<version>.zip`.

## JS bridge (`window.pywebview.api`, all async, return JSON-able values)

```ts
pick_folder(title?: string, initial?: string): Promise<string | null>
pick_case(): Promise<string | null>                  // choose a .case folder (or its case.db)
save_file(default_name: string, filter?: string): Promise<string | null>   // filter: 'HTML report (*.html)' or 'zip'
copy_file(src: string, dst: string): Promise<boolean>   // src: local file, or an app URL path '/api/...' (downloaded)
reveal(path: string): Promise<void>                  // open Explorer with the file selected
open_examiner(case_path: string): Promise<void>      // launch/forward to Case Examiner
open_processor(case_path?: string): Promise<void>
recent_cases(): Promise<{path: string, name: string, opened_at: string}[]>
add_recent(path: string): Promise<void>
app_info(): Promise<{app: 'processor'|'examiner', version: string, data_dir: string, default_case_dir: string,
                     initial_case?: string|null, frozen: boolean, platform: string}>
set_title(title: string): Promise<void>              // pass the case name; the shell prefixes the app name
// additions (shell agent)
open_window(url: string, title?: string): Promise<boolean>  // new window of this app on a local page path,
                                                     // e.g. '/examine/cases/<id>/item/<n>?popout=1' (own auth)
close_window(): Promise<void>                        // close the calling window
exit(): Promise<void>                                // quit (same running-job confirmation as closing)
open_external(src: string, name?: string): Promise<boolean>  // http(s) link -> default browser; '/api/...' or a
                                                     // local file -> default application (executables refused)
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
