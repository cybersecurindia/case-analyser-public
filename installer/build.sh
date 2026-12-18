#!/usr/bin/env bash
# Builds the two Windows setup programs on Linux/macOS (no Windows, no cgo needed):
#
#   dist/CaseAnalyserSetup.exe   full edition  (Case Processor + Case Examiner)
#   dist/CaseExaminerSetup.exe   reader edition (free Case Examiner)
#
#   installer/build.sh           sync scripts, vet, test, build both, print SHA-256
#   installer/build.sh test      sync scripts, vet + unit tests only
#
# Each exe carries windows/install.ps1 + windows/versions.json exactly as they are in this checkout.
# Version = TOOL_VERSION from analyser/core/case.py + git short sha.
#
# Code signing (optional, removes most SmartScreen warnings) - set before running:
#   SIGN_CMD='osslsigncode sign -pkcs12 cert.pfx -pass "$PFX_PASS" -n "Case Analyser Setup" \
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

# 2. version
tool_version="$(sed -n 's/^TOOL_VERSION *= *"\([^"]*\)".*/\1/p' "$root/analyser/core/case.py" | head -n1)"
[ -n "$tool_version" ] || { echo "TOOL_VERSION not found in analyser/core/case.py" >&2; exit 1; }
sha="$(git -C "$root" rev-parse --short HEAD 2>/dev/null || echo nogit)"
dirty=""
if ! git -C "$root" diff --quiet -- windows installer 2>/dev/null; then dirty=".dirty"; fi
version="${tool_version}+${sha}${dirty}"
filever="$(echo "$tool_version" | sed 's/[^0-9.].*//').0"
echo "version: $version"

# 3. checks (the Go unit tests run on the build machine; vet is run for Windows)
GOOS=windows GOARCH=amd64 go vet ./...
go vet ./...
go test ./...
[ "${1:-}" = "test" ] && exit 0

# 4. build
mkdir -p "$dist"
build_one() {   # edition  exe-name  product-name
    local edition="$1" name="$2" product="$3"
    rm -f "$here"/rsrc_windows_*.syso
    mkdir -p winres
    sed -e "s/@FILEVER@/$filever/g" -e "s/@VERSION@/$version/g" -e "s/@PRODUCT@/$product/g" -e "s/@EXENAME@/$name/g" \
        winres.template.json > winres/winres.json
    go run "github.com/tc-hib/go-winres@${WINRES_VERSION}" make --in winres/winres.json --arch amd64 --out rsrc
    CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath \
        -ldflags "-s -w -X main.edition=$edition -X main.version=$version" -o "$dist/$name.exe" .
    rm -f "$here"/rsrc_windows_*.syso
    if [ -n "${SIGN_CMD:-}" ]; then
        IN="$dist/$name.exe" OUT="$dist/$name.signed.exe" bash -c "$SIGN_CMD"
        mv "$dist/$name.signed.exe" "$dist/$name.exe"
        echo "signed: $name.exe"
    fi
}
build_one full   CaseAnalyserSetup "Case Analyser"
build_one reader CaseExaminerSetup "Case Examiner"

# 5. checksums
( cd "$dist" && sha256sum CaseAnalyserSetup.exe CaseExaminerSetup.exe | tee SHA256SUMS.txt && ls -l CaseAnalyserSetup.exe CaseExaminerSetup.exe )
