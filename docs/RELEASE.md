# Releases, versioning and the stable update channel

Policy: `docs/validation/release-policy.md`. This file is the procedure. Nothing here has been executed for 1.0.0
yet: no tag or release exists until a maintainer performs the steps below.

## 1. Single source of the version

`analyser/core/version.py`:

* `__version__ = "1.0.0"` — semantic version, changed only in a release commit.
* `build_info()` — git commit, dirty flag and build date, from (first match): environment `CA_BUILD_SHA` /
  `CA_BUILD_DATE`; the git checkout; `analyser/core/_build_info.json` (frozen builds, written by
  `WRITE_BUILD_INFO=1 installer/build.sh`, git-ignored); `source.json` written by the Windows installer / updater
  (commit that was installed); otherwise "unknown".
* `TOOL_VERSION` = `__version__` or `__version__+<commit>[.dirty]`. It is what Help › About, `/api/health`,
  `/api/version`, every report / export manifest / certificate / validation report, `manifest.json`, the case's
  `tool_version` and each sealed audit row (`audit_chain.tool_version`) show.

`installer/build.sh` reads `__version__` from the same file (the Windows file version is `MAJOR.MINOR.PATCH.0`).

## 2. Making a release (maintainer)

1. Make sure `main` is green: `pytest -q`, `cd web && npx tsc --noEmit -p .`, UI checks.
2. Set `__version__` in `analyser/core/version.py` (e.g. `1.0.0`), update release notes, commit.
3. Build the UI into `analyser/api/static` (`cd web && npm ci && npm run build`) and commit it if the release ships
   the built UI from the repository.
4. Run the validation suite on a clean reference installation of that commit and have it signed off:
   `python tools/validate.py --examiner "<name>"` → `validation/reports/validation-report-*.pdf/.json`.
5. Tag: `git tag -a v1.0.0 -m "Case Analyser 1.0.0"` (preferably `-s` for a GPG-signed tag) and
   `git push origin v1.0.0`.
6. Build the installers from the tag on a clean checkout:
   `git checkout v1.0.0 && RELEASE=1 SIGN_PFX=... SIGN_PFX_PASS=... installer/build.sh`
   (`RELEASE=1` refuses an untagged or dirty tree.)
7. Publish `dist/CaseAnalyserSetup.exe`, `dist/CaseExaminerSetup.exe` and `dist/SHA256SUMS.txt` as the GitHub
   release for the tag, and the SHA-256 values in the release notes. Customers compare them with
   `Get-FileHash <file> -Algorithm SHA256` before installing.

## 3. Reproducible installer build

The setup exes are small Go programs that carry `windows/install.ps1` and `windows/versions.json`; the application
itself is downloaded by the installer from GitHub at the requested ref and its third-party downloads are pinned by
SHA-256 in `versions.json`. `installer/build.sh` builds with `-trimpath`, a pinned `go-winres` version and
`SOURCE_DATE_EPOCH` = the commit time, so the same tag and the same Go toolchain give the same unsigned exe.
Record the Go version (`go version`) with the release. Signing adds a timestamped signature, so signed exes differ
between signing runs; compare unsigned builds when checking reproducibility.

To install exactly a release: `CaseAnalyserSetup.exe /version=v1.0.0` (this also pins the installation: no
automatic updates).

## 4. Code signing hook

No certificate is stored in the repository. Provide the customer's code-signing certificate at build time:

* Linux / macOS build (osslsigncode):
  `SIGN_PFX=/secure/customer.pfx SIGN_PFX_PASS='…' SIGN_TIMESTAMP_URL=http://timestamp.digicert.com installer/build.sh`
* custom command: `SIGN_CMD='…'` (run once per exe with `IN`, `OUT`, `PRODUCT` set).
* Windows: sign the finished files with the customer's certificate, e.g.
  `signtool sign /fd SHA256 /f customer.pfx /p <password> /tr http://timestamp.digicert.com /td SHA256 dist\CaseAnalyserSetup.exe dist\CaseExaminerSetup.exe`
  then regenerate `SHA256SUMS.txt`.

## 5. Update channels (auto-updater `windows/update.ps1`)

| Channel | How to select | What is installed |
|---|---|---|
| `stable` | a file `channel.txt` containing `stable` in `%LOCALAPPDATA%\CaseAnalyser\` (or in the install folder) | only tagged releases `vMAJOR.MINOR.PATCH` (no pre-releases): the newest by version number |
| branch (default) | no `channel.txt` | the newest commit of the installed branch (`main` by default) — development builds |
| pinned | `pinned.txt` in the install folder (`/noupdate` or `/version=` at setup) | nothing; the installation never changes |

Stable channel lookup: GitHub tags API `https://api.github.com/repos/<owner>/<repo>/tags?per_page=100`; if that is not
reachable and git is installed, `git ls-remote --tags <repo>.git`; if neither answers, nothing is changed and the
updater tries again on its next run. The selected tag is then installed exactly like a branch update (zip download of
that commit, or `git fetch` of the tag), recorded in `source.json`, and the quick tests run afterwards.

Recommendation for casework machines: `stable` channel, and install a new release only after its validation report
has been signed off (or keep `pinned.txt` and update deliberately).

## 6. What still needs a person

* Creating the tag, the GitHub release and publishing the SHA-256 values.
* The customer's code-signing certificate and signing.
* Signing off the validation report for the release.
* Frozen (PyInstaller) builds: add `validation/`, `tools/validate.py`, `tools/coverage_report.py` and
  `docs/validation/` to `packaging/case_analyser.spec` if the validation suite must run inside the frozen build.
