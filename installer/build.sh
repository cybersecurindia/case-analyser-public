#!/usr/bin/env bash
# Builds the two Windows setup programs on Linux/macOS (no Windows, no cgo needed):
#
#   dist/CaseAnalyserSetup.exe   full edition  (Arcanix MIRA Process + MIRA Examine)
#   dist/CaseExaminerSetup.exe   reader edition (free Arcanix MIRA Examine)
#
#   installer/build.sh           sync scripts, vet, test, build both, print SHA-256
#   installer/build.sh test      sync scripts, vet + unit tests only
#
# Each exe carries windows/install.ps1 + windows/versions.json exactly as they are in this checkout.
# Version = __version__ from analyser/core/version.py + git short sha (docs/RELEASE.md).
#
# Code signing hook (optional; the customer's certificate is never stored in the repository) - either:
#   SIGN_PFX=/secure/customer.pfx SIGN_PFX_PASS=... SIGN_TIMESTAMP_URL=http://timestamp.digicert.com installer/build.sh
#     -> osslsigncode with the customer's PFX (Linux/macOS); on Windows sign the finished exes with
#        signtool sign /fd SHA256 /f customer.pfx /p ... /tr <timestamp-url> /td SHA256 dist\*.exe
# or a fully custom command:
#   SIGN_CMD='osslsigncode sign -pkcs12 cert.pfx -pass "$PFX_PASS" -n "Arcanix MIRA Setup" \
#             -t http://timestamp.digicert.com -in "$IN" -out "$OUT"'
# SIGN_CMD is run once per exe with IN=<unsigned exe> OUT=<signed exe>. On Windows use signtool on the
# finished files instead (see docs/INSTALLER.md).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(dirname "$here")"
dist="$root/dist"
WINRES_VERSION="${WINRES_VERSION:-v0.3.3}"
cd "$here"

# 1. the scripts the exe carries (go:embed cannot reach outside the module folder)
mkdir -p embedded
cp "$root/windows/install.ps1" "$root/windows/versions.json" embedded/

# 2. version - single source: __version__ in analyser/core/version.py (docs/RELEASE.md)
tool_version="$(sed -n 's/^__version__ *= *"\([^"]*\)".*/\1/p' "$root/analyser/core/version.py" | head -n1)"
[ -n "$tool_version" ] || { echo "__version__ not found in analyser/core/version.py" >&2; exit 1; }
sha="$(git -C "$root" rev-parse --short HEAD 2>/dev/null || echo nogit)"
dirty=""
if ! git -C "$root" diff --quiet -- windows installer 2>/dev/null; then dirty=".dirty"; fi
version="${tool_version}+${sha}${dirty}"
filever="$(echo "$tool_version" | sed 's/[^0-9.].*//').0"
echo "version: $version"
# Release builds (docs/RELEASE.md): RELEASE=1 refuses a dirty tree or a HEAD that is not tagged v<__version__>.
if [ "${RELEASE:-0}" = "1" ]; then
    tag="$(git -C "$root" describe --tags --exact-match HEAD 2>/dev/null || true)"
    [ "$tag" = "v$tool_version" ] || { echo "RELEASE=1: HEAD is not tagged v$tool_version (found '${tag:-none}')" >&2; exit 1; }
    git -C "$root" diff --quiet HEAD || { echo "RELEASE=1: working tree has uncommitted changes" >&2; exit 1; }
fi
# Reproducible build inputs: fixed timestamps for archives/compilers that honour SOURCE_DATE_EPOCH.
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git -C "$root" log -1 --format=%ct 2>/dev/null || date +%s)}"
build_date="$(date -u -d "@$SOURCE_DATE_EPOCH" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u +%Y-%m-%dT%H:%M:%SZ)"
# Build identifiers for a frozen (PyInstaller) build of the application: WRITE_BUILD_INFO=1 writes
# analyser/core/_build_info.json (read by analyser/core/version.py when there is no .git; git-ignored).
if [ "${WRITE_BUILD_INFO:-0}" = "1" ]; then
    printf '{"version": "%s", "git_sha": "%s", "git_dirty": %s, "build_date": "%s", "tag": "%s"}\n' \
        "$tool_version" "$sha" "$([ -n "$dirty" ] && echo true || echo false)" "$build_date" "${tag:-}" \
        > "$root/analyser/core/_build_info.json"
fi

# 3. checks (the Go unit tests run on the build machine; vet is run for Windows)
GOOS=windows GOARCH=amd64 go vet ./...
go vet ./...
go test ./...
[ "${1:-}" = "test" ] && exit 0

# 4. build
mkdir -p "$dist"
build_one() {   # edition  exe-name  product-name  icon (packaging/branding)
    local edition="$1" name="$2" product="$3" icon="$4"
    rm -f "$here"/rsrc_windows_*.syso
    mkdir -p winres
    sed -e "s/@FILEVER@/$filever/g" -e "s/@VERSION@/$version/g" -e "s/@PRODUCT@/$product/g" -e "s/@EXENAME@/$name/g" -e "s/@ICON@/$icon/g" \
        winres.template.json > winres/winres.json
    go run "github.com/tc-hib/go-winres@${WINRES_VERSION}" make --in winres/winres.json --arch amd64 --out rsrc
    CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath \
        -ldflags "-s -w -X main.edition=$edition -X main.version=$version" -o "$dist/$name.exe" .
    rm -f "$here"/rsrc_windows_*.syso
    if [ -z "${SIGN_CMD:-}" ] && [ -n "${SIGN_PFX:-}" ]; then
        SIGN_CMD='osslsigncode sign -pkcs12 "$SIGN_PFX" -pass "$SIGN_PFX_PASS" -n "$PRODUCT" -h sha256 \
                  -t "${SIGN_TIMESTAMP_URL:-http://timestamp.digicert.com}" -in "$IN" -out "$OUT"'
    fi
    if [ -n "${SIGN_CMD:-}" ]; then
        PRODUCT="$product" IN="$dist/$name.exe" OUT="$dist/$name.signed.exe" SIGN_PFX="${SIGN_PFX:-}" \
            SIGN_PFX_PASS="${SIGN_PFX_PASS:-}" SIGN_TIMESTAMP_URL="${SIGN_TIMESTAMP_URL:-}" bash -c "$SIGN_CMD"
        mv "$dist/$name.signed.exe" "$dist/$name.exe"
        echo "signed: $name.exe"
    fi
}
# exe names stay CaseAnalyserSetup / CaseExaminerSetup (published download links); product names are Arcanix MIRA
build_one full   CaseAnalyserSetup "Arcanix MIRA" mira-setup.ico
build_one reader CaseExaminerSetup "Arcanix MIRA Examine" mira-examine.ico

# 5. checksums
( cd "$dist" && sha256sum CaseAnalyserSetup.exe CaseExaminerSetup.exe | tee SHA256SUMS.txt && ls -l CaseAnalyserSetup.exe CaseExaminerSetup.exe )
