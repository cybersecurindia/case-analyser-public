# Setup programs (`CaseAnalyserSetup.exe`, `CaseExaminerSetup.exe`)

One small exe to hand to a reviewer: they double-click it, it downloads what is needed, installs for the
current user (no administrator rights) and starts the application.

| File | Edition | Installs |
|---|---|---|
| `CaseAnalyserSetup.exe` | full | **MIRA Process** + **MIRA Examine** |
| `CaseExaminerSetup.exe` | reader (free, licence-free viewer) | **MIRA Examine** only - same engine, `edition.txt` = `reader` |

Both are the same program (`installer/`, Go, about 2.3 MB each) with the edition baked in. The exe contains
`windows/install.ps1` and `windows/versions.json`; everything else comes from the internet or from an offline
`payload` folder. Windows 10/11 64-bit.

> **Before handing out an exe:** push the commit it should install to the public repository
> (`cybersecurindia/case-analyser-public`). The exe carries only the install script; the application itself
> (including `windows\uninstall.ps1` and `windows\update.ps1`) is downloaded from that repository.

## What happens, step by step

A console window shows numbered steps with a percentage (also in the window title); everything is written to
`%LOCALAPPDATA%\CaseAnalyser\setup.log`. At the end it prints **SETUP FINISHED SUCCESSFULLY** or
**SETUP DID NOT FINISH** with the reason and the log path, and waits for Enter. The exit code is the
script's (0 = success, 1 = setup stopped, 2 = bad option, 3 = PowerShell not found, 4 = internal error).

| Step | What | Source | Size |
|---|---|---|---|
| 1 | checks: 64-bit Windows, folder writable, free space | - | - |
| 2 | application files | `github.com/<repo>/archive/<commit>.zip` (Git is **not** needed and never installed; an existing git checkout is updated with git) | 10 MB |
| 3 | private Python 3.12 in `<folder>\runtime\python`, environment in `<folder>\.venv` | NuGet package `python` (`api.nuget.org/v3-flatcontainer/python/<ver>/python.<ver>.nupkg`, a zip whose `tools\` folder is a complete Python with `venv` and `ensurepip`) | 15 MB |
| 4 | Python libraries (`requirements.txt`) | pypi.org | about 150 MB |
| 5 | 7-Zip and Tesseract OCR, portable in `<folder>\tools` | GitHub releases of `ip7z/7zip` (`7zr.exe` unpacks the 7-Zip installer) and `UB-Mannheim/tesseract` (its installer is unpacked with 7-Zip - nothing is executed) | 2 + 50 MB |
| 6 | OCR language data eng, hin, osd in `<folder>\tools\tessdata` | `tesseract-ocr/tessdata` tag 4.1.0 | 35 MB |
| 7 | Microsoft Edge WebView2 runtime, only if the registry shows it is missing (Windows 11 has it) | Microsoft Evergreen bootstrapper, Authenticode signature checked | 2 MB (+ about 180 MB fetched by it) |
| 8 | `edition.txt`, shortcuts, uninstall entry, auto-update task (or `pinned.txt`) | - | - |
| 9 | final check: the engine imports, archive formats; then the application starts | - | - |

Sizes and times are estimates (not yet measured on Windows). Typical first run: **5-15 minutes** on a normal connection, about **270 MB** downloaded (up to 450 MB when
WebView2 is missing), about **1.2 GB** on disk. Running the exe again repairs/updates in 1-2 minutes:
finished parts are detected and skipped, downloads are cached in `%LOCALAPPDATA%\CaseAnalyser\downloads`.

Fallbacks, in order: private Python -> a Python 3.11+ already on the computer -> winget. Portable 7-Zip /
Tesseract -> an existing installation in Program Files is reused -> Tesseract's own silent installer
(`/S /CurrentUser /D=<folder>`, run without elevation) -> winget (may show a Windows permission prompt).
Missing OCR/7-Zip/WebView2 are warnings, not failures: the application still works (without OCR / RAR, or in
the web browser instead of its own window).

Nothing is written outside these places:

| Where | What |
|---|---|
| `C:\CaseAnalyser` (or `/dir=`) | application, `runtime\python`, `.venv`, `tools`, `edition.txt`, `source.json`, `pinned.txt`, `cases\` |
| `%LOCALAPPDATA%\CaseAnalyser` | logs (`setup.log`, `install.log`, `update.log`, `launch.log`), status files, download cache |
| Start menu > Arcanix MIRA, desktop | shortcuts |
| `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\CaseAnalyser` | uninstall entry (Settings > Apps) |
| Task Scheduler: *Case Analyser Auto-Update* | only when automatic updates are on |

No PATH change, no system Python, no services, no machine-wide registry keys.

## Options

```
CaseAnalyserSetup.exe [/quiet] [/dir=<folder>] [/noshortcuts] [/noupdate] [/version=<ref>] [/nolaunch] [/payload=<folder>]
```

| Option | Effect |
|---|---|
| `/quiet` | no "press Enter", application is not started; for scripted installs (exit code tells the result) |
| `/dir=D:\CaseAnalyser` | install folder (default `C:\CaseAnalyser`) |
| `/noshortcuts` | no desktop shortcuts (Start-menu entries are always created) |
| `/noupdate` | no auto-update task; writes `pinned.txt` so the installed version never changes |
| `/version=<branch, tag or commit>` | install exactly this version and pin it (implies `/noupdate`) |
| `/nolaunch` | do not start the application at the end |
| `/payload=<folder>` | offline files folder (default: `payload` next to the exe) |

**For a review panel use a pinned build**, so every reviewer sees the same version and nothing changes
during the review:

```
CaseAnalyserSetup.exe /version=<commit id or tag>
```

Without `/noupdate` or `/version` the installation follows the `main` branch: a hidden task checks every 15
minutes and at sign-in (see `docs/WINDOWS_SETUP.md`). *Start menu > Arcanix MIRA > Update Arcanix MIRA now*
explains the pin when the installation is pinned. To unpin: delete `<folder>\pinned.txt`, or run setup again
without those options.

Installing the reader over an existing full installation keeps the full edition (it already includes Case
Examiner). Installing the full edition over a reader upgrades it.

The same script still works without the exe (options as environment variables `CA_EDITION`, `CA_DIR`,
`CA_REF`, `CA_NO_AUTOUPDATE`, `CA_NO_SHORTCUTS`, `CA_QUIET`, `CA_PAYLOAD`, `CA_REPO`):

```powershell
$env:CA_EDITION = 'reader'; irm https://raw.githubusercontent.com/cybersecurindia/case-analyser-public/main/windows/install.ps1 | iex
```

## Offline bundle (air-gapped labs)

On a Windows computer **with** internet, in a checkout of the repository:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File windows\make-offline-bundle.ps1 -Out D:\CaseAnalyserOffline -Ref <commit or tag>
copy dist\CaseAnalyserSetup.exe D:\CaseAnalyserOffline\
```

This fills `D:\CaseAnalyserOffline\payload\` with every pinned file from `versions.json` (checked against its
SHA-256), `case-analyser-source.zip`, the full WebView2 installer
(`MicrosoftEdgeWebView2RuntimeInstallerX64.exe`) and `wheels\` (all Python libraries). Copy the folder to a USB
drive and run the exe on the offline computer: files found in `payload\` are used instead of the internet
(a damaged or wrong-version file is reported and ignored). Use `/noupdate` there - the update task would only
log "offline". The bundle is roughly 600 MB (estimate).

## Pinned downloads: `windows/versions.json`

Every third-party download has a fixed version, URL, minimum size and SHA-256; a file that does not match is
discarded. Vendors that publish no checksum list (7-Zip, UB-Mannheim) are pinned with the SHA-256 of the
release asset as downloaded when the pin was made; the NuGet Python package can be cross-checked against the
`packageHash` (SHA-512) in NuGet's catalog. The WebView2 installers are evergreen (no fixed hash) and are
accepted only with a valid Microsoft Authenticode signature.

To update a pin: change `version`, `file`, `url` in `windows/versions.json`, download the file, put its
`sha256sum` and a `min_size` a little below its size into the entry, **copy the whole JSON into the
`$CA_BuiltinVersions` block of `windows/install.ps1`** (used by `irm | iex`), run
`pytest tests/test_installer_scripts.py` (checks that both copies match) and rebuild the exes.

## Building

```bash
installer/build.sh        # needs Go 1.24+ and internet for the first run (Go modules); Linux, macOS or WSL
```

It copies the scripts into `installer/embedded/`, runs `go vet` (for Windows and the build machine) and the
unit tests, builds `dist/CaseAnalyserSetup.exe` and `dist/CaseExaminerSetup.exe` (version = `TOOL_VERSION` +
git short sha; icon `packaging/branding/mira-setup.ico` (reader edition: `mira-examine.ico`), version information and an `asInvoker` manifest are embedded
with `go-winres`, no cgo) and prints their SHA-256 (also `dist/SHA256SUMS.txt`). Publish the checksums with the
files so recipients can verify them: `Get-FileHash CaseAnalyserSetup.exe`.

### Code signing and SmartScreen

The exes are **not signed**. On download, Windows SmartScreen shows "Windows protected your PC" - reviewers
must click **More info > Run anyway**; some antivirus products are also suspicious of small unsigned
downloaders. A file copied from a USB drive or a network share (no "downloaded from the internet" mark) does
not trigger SmartScreen. Signing with the organisation's code-signing certificate removes or reduces the
warning (immediately with an EV certificate; with a standard certificate after the file has built reputation).

* On Windows, after `build.sh`:
  `signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /f cert.pfx /p <password> dist\CaseAnalyserSetup.exe dist\CaseExaminerSetup.exe`
  (or `/sha1 <thumbprint>` for a certificate on a token/HSM), then re-create `SHA256SUMS.txt`.
* On Linux, inside the build: set `SIGN_CMD` (run per exe with `$IN`/`$OUT`), for example
  `SIGN_CMD='osslsigncode sign -pkcs12 cert.pfx -pass "$PFX_PASS" -n "Arcanix MIRA Setup" -t http://timestamp.digicert.com -in "$IN" -out "$OUT"' installer/build.sh`

## Renamed product: Case Analyser -> Arcanix MIRA

Shortcuts are now *Arcanix MIRA Process* / *Arcanix MIRA Examine* (desktop and Start menu folder *Arcanix MIRA*,
with *Update Arcanix MIRA now*, *Uninstall Arcanix MIRA*, *Arcanix MIRA folder*). Existing installations are
migrated by `windows/update.ps1` (block `shortcut-migration`): on every run - also when there is nothing to
update, so the run after the update that delivered the new script does it - each shortcut of the former names
(*Case Processor*, *Case Examiner*, Start menu folder *Case Analyser*) **that points at this installation** is
re-created under the new name with the same target, arguments, working folder and window style and the new icon
(`packaging\branding\mira-*.ico`); the old one is deleted only after the new one was saved, and the emptied old
folder is removed. The Settings > Apps entry gets the new display name and publisher *Arcanix* (its registry key
stays `CaseAnalyser`). A fresh `install.ps1` creates the new names and removes old ones of the same folder;
`uninstall.ps1` removes both. Unchanged on purpose: install folder, data folder, scheduled task name *Case Analyser
Auto-Update*, exe names, setup file names (published download links), the Inno Setup `AppId` (upgrades find the
installed copy; `UsePreviousGroup=no` + `[InstallDelete]` move its Start menu entries to *Arcanix MIRA*).

The frozen build (`packaging/case_analyser.spec`) shows a launch splash (`packaging/branding/splash-*.png`) from the
moment the exe starts; the app's own splash window (`analyser/desktop/splash.py`) takes over while the engine starts
and closes when the main window has loaded. Set `CA_NO_SPLASH=1` to skip the in-app splash. Both exes carry an
`asInvoker` manifest: they never ask for administrator rights (imaging a physical disk explains how to start the app
elevated). Version resources: CompanyName *Arcanix*, ProductName *Arcanix MIRA*.

### Taskbar icon (MIRA icon instead of Python)

A source installation runs as `pythonw.exe windows\launch.pyw processor|examiner`, so Windows would group its
windows under *Python* and show the Python icon on the taskbar. Fixed in three places (all best effort; a failure
is logged and never stops start-up or setup):

* `analyser/desktop/winicon.py` sets an explicit AppUserModelID before any window exists - `Arcanix.MIRA.Process` /
  `Arcanix.MIRA.Examine` (also in the frozen exes) - and sends `WM_SETICON` (small + big, `packaging\branding\mira-*.ico`)
  to the main window, every pop-out window and the splash when they are shown.
* `install.ps1` writes the same ID into the *Arcanix MIRA Process* / *Examine* shortcuts (property
  `System.AppUserModel.ID`, block `shortcut-appid`, identical in both scripts), so a pinned shortcut and the running
  window share one taskbar button.
* `update.ps1` does the same for existing installations (end of `shortcut-migration`): once per installation folder
  (marker `%LOCALAPPDATA%\CaseAnalyser\shortcut-appid-v1.txt`), on the first updater run after the update that
  delivered it - or straight away with *Update Arcanix MIRA now*.

Verify on Windows: (1) run *Update Arcanix MIRA now* (or `install.ps1`); `%LOCALAPPDATA%\CaseAnalyser\update.log`
shows `taskbar id set on N shortcut(s)`. (2) Unpin any old Python/MIRA taskbar pins, then start *Arcanix MIRA
Examine* from the Start menu: splash, main window and a pop-out show the MIRA EX icon in the taskbar, title bar
and Alt+Tab, grouped as one button separate from any other Python program; same for *Process* (PR icon).
(3) Right-click the taskbar button > *Pin to taskbar*, close, start from the pin: same button, MIRA icon.
(4) Optional check of a shortcut's ID in PowerShell:
`(New-Object -ComObject Shell.Application).NameSpace("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Arcanix MIRA").ParseName('Arcanix MIRA Examine.lnk').ExtendedProperty('System.AppUserModel.ID')`
should print `Arcanix.MIRA.Examine`. Windows caches taskbar icons: if an old Python icon persists after the steps
above, sign out and in again. Not yet verified on a real Windows machine (unit tests fake the Win32 calls; the
PowerShell helper is parse- and compile-checked with pwsh on Linux).

## Uninstall

*Settings > Apps > Arcanix MIRA > Uninstall*, or *Start menu > Arcanix MIRA > Uninstall Arcanix MIRA*, or

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\CaseAnalyser\windows\uninstall.ps1 [-Quiet] [-RemoveCases]
```

Removes the shortcuts, the update task, the uninstall entry, the download cache and the install folder
(application, private Python, libraries, portable tools). **Cases are kept**: `Documents\Cases` is never
touched, and `<folder>\cases` stays unless `-RemoveCases` is given. WebView2 and anything installed through
winget stay (shared with other programs). Log: `%LOCALAPPDATA%\CaseAnalyser\uninstall.log`.

## Troubleshooting

| Symptom | What to do |
|---|---|
| "Windows protected your PC" | unsigned exe - *More info > Run anyway*, or sign the exe (above) |
| Setup stopped at step 2/3/4 with a download error | internet/proxy/firewall: `github.com`, `codeload.github.com`, `api.nuget.org`, `pypi.org`, `files.pythonhosted.org`, `raw.githubusercontent.com` must be reachable; run the exe again (it continues), or use an offline bundle |
| "could not replace the application files" | close MIRA Process / MIRA Examine and run the exe again |
| "this computer does not allow script files" | informational: a policy blocks `.ps1` files, setup continues with the direct method. If PowerShell itself is blocked (AppLocker / Constrained Language Mode) ask the administrator to allow it |
| Cannot create `C:\CaseAnalyser` | use `/dir=` with a folder the user may write to, e.g. `/dir=%LOCALAPPDATA%\Programs\CaseAnalyser` |
| WebView2 warning | the application opens in the web browser instead; install "WebView2 Runtime" from Microsoft later |
| Tesseract / 7-Zip warning | OCR / RAR-CAB-ISO support is missing until installed; run the exe again when online |
| The application does not start | `%LOCALAPPDATA%\CaseAnalyser\launch.log`; run the exe again (repair) |
| Antivirus quarantines the exe or `7zr.exe` | restore/allow it; verify the SHA-256 against `SHA256SUMS.txt` / `versions.json` |

Always send `%LOCALAPPDATA%\CaseAnalyser\setup.log` with a problem report.

## What has and has not been tested

Built and checked on Linux: Go unit tests (options, log handling, a stand-in PowerShell process: arguments,
environment, streaming, exit code), `go vet` for Windows, PowerShell syntax of every script, every pinned URL
downloaded and hashed, the source-zip swap, payload/hash verification and steps 1-3 of `install.ps1` run under
PowerShell 7 on Linux, the 7-Zip and Tesseract installers unpacked with 7-Zip to confirm the expected layout.
**Not yet run on real Windows:** the exe itself, the private-Python/portable-tools path end to end, WebView2
installation, the uninstall script and the zip-based updater. Run one full install + uninstall on a clean
Windows 10 and a Windows 11 machine before sending the exe to the panel.
