# Windows setup

## Setup program (recommended)

Run **`CaseAnalyserSetup.exe`** (Case Processor + Case Examiner) or **`CaseExaminerSetup.exe`** (free Case
Examiner reader). It downloads and installs everything for the current user - no administrator rights, no Git,
no system Python - and starts the application. Options, offline bundle, uninstall and troubleshooting:
[INSTALLER.md](INSTALLER.md).

## One-line install (same script, without the exe)

Open **PowerShell** (Start menu → type `PowerShell` → Enter) and paste this one line:

```powershell
irm https://raw.githubusercontent.com/cybersecurindia/case-analyser-public/main/windows/install.ps1 | iex
```

It downloads Case Analyser to `C:\CaseAnalyser` (an existing git checkout there is updated in place; your
`cases`, `.venv` and `tools` are kept), sets up a private Python 3.12 in `runtime\python` (an existing healthy
`.venv` is reused), installs the libraries, portable 7-Zip and Tesseract OCR in `tools\` (existing
installations are reused), OCR language data and the WebView2 runtime if missing, creates **Case Processor**
and **Case Examiner** shortcuts on the desktop and in Start menu → Case Analyser, registers an uninstall
entry and turns on **automatic updates**. Run it again any time to repair. Reader edition:
`$env:CA_EDITION = 'reader'` before the line; all options are listed at the top of `windows/install.ps1`.

### Automatic updates
A hidden task (*Case Analyser Auto-Update*) checks GitHub every 15 minutes and at sign-in. When there is a new
version it installs it (with git in a git checkout, otherwise by downloading the source zip and swapping the
application files), installs any new libraries, runs the quick tests and shows a Windows notification
("Case Analyser updated – …" or "tests FAILED"). If the laptop was off, it catches up right after sign-in.
* Update immediately: Start menu → Case Analyser → **Update Case Analyser now**.
* Logs: `%LOCALAPPDATA%\CaseAnalyser\update.log`, last result in `update-status.json`.
* Turn off: Task Scheduler → *Case Analyser Auto-Update* → Disable.
* **Pinned installations** (setup run with `/noupdate` or `/version=`, or a `pinned.txt` in the install
  folder) never update; delete `pinned.txt` or run setup again without those options to follow `main` again.

### Uninstall
Settings → Apps → Case Analyser, or Start menu → Case Analyser → **Uninstall Case Analyser**. Cases are kept.

---

# Manual setup

`setup.bat` does all of this automatically. Use this page if winget is unavailable or something fails.

**Machine:** Windows 10/11 64-bit, 4+ cores, 8 GB+ RAM, SSD with free space ≈ size of the data you ingest.

| # | Install | winget command | Why |
|---|---|---|---|
| 1 | Python 3.12 (64-bit) — tick *Add python.exe to PATH* if using the python.org installer | `winget install -e --id Python.Python.3.12` | runtime |
| 2 | Git | `winget install -e --id Git.Git` | get the code |
| 3 | Tesseract OCR (UB-Mannheim build; tick *Hindi* under additional languages if installing by hand) | `winget install -e --id UB-Mannheim.TesseractOCR` | OCR of scanned PDFs / TIFF / screenshots |
| 4 | 7-Zip | `winget install -e --id 7zip.7zip` | RAR, CAB, ISO, WIM, ARJ, split archives … |
| 5 | *(optional)* Node.js LTS | `winget install -e --id OpenJS.NodeJS.LTS` | only to modify the UI (a built UI is included) |
| 6 | *(optional)* long paths, as Administrator | `reg add HKLM\SYSTEM\CurrentControlSet\Control\FileSystem /v LongPathsEnabled /t REG_DWORD /d 1 /f` | very deep evidence folder paths |

Open a **new** terminal after installing, then:

```bat
git clone <repo-url> C:\CaseAnalyser
cd C:\CaseAnalyser
setup.bat                      :: venv + Python libraries (incl. libpff for PST/OST, rarfile, pypdfium2) + OCR language data
start.bat                      :: http://127.0.0.1:8765
```

Optional pip-only OCR fallback (no Hindi) for machines where Tesseract cannot be installed:
`.venv\Scripts\pip install -r requirements-optional.txt`

## Verify

```bat
.venv\Scripts\activate
python -m analyser.extract.ocr          :: should list tesseract with eng + hin
pytest -q                               :: full test suite
```
While running, <http://127.0.0.1:8765/api/system> shows the detected OCR engines and archive tools.
Tool locations can be overridden with environment variables `ANALYSER_TESSERACT`, `ANALYSER_7Z`, `ANALYSER_UNRAR`.

## Tips
* Add a Windows Defender exclusion for the `cases` folder — real-time scanning of every write slows ingest noticeably.
* The demo dataset contains a harmless fake `.exe` stub; Defender may flag it — expected.
* Use test exports only on a development machine, never live case evidence.
