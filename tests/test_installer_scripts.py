"""Windows installer scripts: syntax (PowerShell parser), ASCII-only content, pinned versions, shared code.

The scripts cannot be executed on Linux; these tests catch what can be caught without Windows.
PowerShell 7 is used only as a parser (env PWSH, or `pwsh` on PATH); the parse test is skipped without it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WIN = ROOT / "windows"
PS1 = sorted(WIN.glob("*.ps1"))
SHARED = re.compile(r"# >>> shared-source-swap.*?# <<< shared-source-swap", re.S)

PARSE = r"""
$bad = 0
foreach ($f in $args) {
    $errs = $null; $toks = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$toks, [ref]$errs)
    foreach ($e in $errs) { $bad++; Write-Output ("{0}:{1}: {2}" -f $f, $e.Extent.StartLineNumber, $e.Message) }
}
exit $bad
"""


def _pwsh() -> str | None:
    cands = [os.environ.get("PWSH"), shutil.which("pwsh"), shutil.which("powershell")]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def _text(p: Path) -> str:
    return p.read_bytes().decode("utf-8").replace("\r\n", "\n")


def test_expected_scripts_exist():
    names = {p.name for p in PS1}
    assert {"install.ps1", "update.ps1", "uninstall.ps1", "make-offline-bundle.ps1"} <= names


@pytest.mark.parametrize("path", PS1 + [WIN / "update-hidden.vbs", WIN / "versions.json"], ids=lambda p: p.name)
def test_ascii_only(path: Path):
    # Windows PowerShell 5.1 reads BOM-less files in the ANSI code page: anything non-ASCII would be mangled
    data = path.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf"), "no BOM (irm | iex and the exe write the file as-is)"
    bad = [(i, b) for i, b in enumerate(data) if b > 126 or (b < 32 and b not in (9, 10, 13))]
    assert not bad, f"non-ASCII bytes at offsets {bad[:5]}"


def test_powershell_parses(tmp_path: Path):
    exe = _pwsh()
    if not exe:
        pytest.skip("PowerShell (pwsh) not available")
    script = tmp_path / "parse.ps1"
    script.write_text(PARSE)
    r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-File", str(script), *map(str, PS1)],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("path", PS1, ids=lambda p: p.name)
def test_no_powershell7_only_syntax(path: Path):
    # the scripts run in Windows PowerShell 5.1; pwsh 7 would happily parse these
    code = "\n".join(l for l in _text(path).split("\n") if not l.lstrip().startswith("#"))
    for pat, what in ((r"\?\?", "null-coalescing ??"), (r"\?\.", "null-conditional ?."), (r"\s&&\s|\s\|\|\s", "&& / ||"),
                      (r"\)\s\?\s[^:\n]+\s:\s", "ternary ?:"), (r"-Parallel\b", "ForEach-Object -Parallel"),
                      (r"`e\[", "`e escape")):
        assert not re.search(pat, code), f"{path.name}: {what} is not available in Windows PowerShell 5.1"


def test_builtin_versions_match_versions_json():
    master = json.loads(_text(WIN / "versions.json"))
    m = re.search(r"\$CA_BuiltinVersions = @'\n(.*?)\n'@", _text(WIN / "install.ps1"), re.S)
    assert m, "built-in versions here-string not found in install.ps1"
    assert json.loads(m.group(1)) == master


def test_versions_are_pinned_and_hashed():
    files = json.loads(_text(WIN / "versions.json"))["files"]
    names = [f["file"] for f in files.values()]
    assert len(names) == len(set(names)), "payload file names must be unique"
    for key, f in files.items():
        assert f["url"].startswith("https://"), key
        assert int(f["min_size"]) > 0, key
        assert not re.search(r"[\\/]", f["file"]), key
        if key.startswith("webview2"):          # evergreen Microsoft installers: checked by Authenticode signature
            assert f["sha256"] == ""
            continue
        assert re.fullmatch(r"[0-9a-f]{64}", f["sha256"]), f"{key}: pinned files need a SHA-256"
        assert f["version"] in f["url"], f"{key}: the URL must contain the pinned version"
        assert "/main/" not in f["url"] and "/latest/" not in f["url"], key


def test_shared_source_swap_block_identical():
    a = SHARED.search(_text(WIN / "install.ps1"))
    b = SHARED.search(_text(WIN / "update.ps1"))
    assert a and b
    assert a.group(0) == b.group(0), "copy the shared-source-swap block from install.ps1 into update.ps1"
    block = a.group(0)
    for keep in (".venv", "tools", "runtime", "cases", "edition.txt", "pinned.txt", "source.json"):
        assert f"'{keep}'" in block


def test_install_contract():
    s = _text(WIN / "install.ps1")
    first_code = next(l for l in s.split("\n") if l.strip() and not l.lstrip().startswith("#"))
    assert first_code.startswith("param("), "param() must be the first statement (-File and iex both need it)"
    for p in ("$Edition", "$InstallDir", "$Ref", "$PayloadDir", "$NoAutoUpdate", "$NoShortcuts", "$Quiet", "$Launch"):
        assert p in s.split(")\n\n", 1)[0], p
    for env in ("CA_EDITION", "CA_DIR", "CA_REF", "CA_PAYLOAD", "CA_NO_AUTOUPDATE", "CA_NO_SHORTCUTS", "CA_QUIET", "CA_REPO"):
        assert f"$env:{env}" in s, env
    assert "Git.Git" not in s, "Git must never be installed"
    assert "archive/$want.zip" in s
    assert "edition.txt" in s and "pinned.txt" in s
    assert r"CurrentVersion\Uninstall\CaseAnalyser" in s
    assert "F3017226-FE2A-4295-8BDF-00C3A9A7E4C5" in s            # WebView2 runtime client id
    assert "RunAs" not in s.replace("RunAsInvoker", ""), "setup must not elevate itself"
    # progress lines the exe parses: [n/N  pp%]
    pcts = [int(x) for x in re.findall(r"^\s+Step \d+ (\d+) '", s, re.M)]
    assert len(pcts) == 9 and pcts == sorted(pcts) and pcts[-1] < 100
    assert re.search(r"if \(\$CA_FileMode\) \{ exit \$CA_ExitCode \}", s)


def test_update_respects_pin_and_zip_installs():
    s = _text(WIN / "update.ps1")
    assert s.index("pinned.txt") < s.index("Get-RemoteSha $repo $ref"), "the pin check must come before any network use"
    assert "Install-SourceZip $zip $Dir" in s and "FETCH_HEAD" in s
    assert "origin/main" not in s


def test_uninstall_keeps_cases_by_default():
    s = _text(WIN / "uninstall.ps1")
    assert "$RemoveCases" in s and "$keep = @('cases')" in s
    assert "is not an Arcanix MIRA installation" in s


def test_launcher_honours_reader_edition():
    s = (WIN / "launch.pyw").read_text(encoding="utf-8")
    compile(s, "launch.pyw", "exec")
    assert "edition.txt" in s and "CASE_ANALYSER_EDITION" in s


def test_embedded_copy_is_current():
    # installer/build.sh copies the scripts into installer/embedded before compiling; a stale copy = stale exe
    emb = ROOT / "installer" / "embedded"
    if not emb.is_dir():
        pytest.skip("installer/embedded not generated (run installer/build.sh)")
    for name in ("install.ps1", "versions.json"):
        assert _text(emb / name) == _text(WIN / name), f"installer/embedded/{name} is stale - run installer/build.sh"
