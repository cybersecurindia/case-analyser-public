"""External archive tools: detection (Windows + Linux/macOS) and 7-Zip / UnRAR CLI helpers.

Python handles zip / 7z / tar / gz / bz2 / xz / zst natively. Everything else
(RAR extraction, CAB, ISO, ARJ, LZH, WIM, DMG, XAR, CPIO, AR/DEB, RPM, .Z,
split archives, zip methods Python lacks such as AES/Deflate64/PPMd) goes
through a command-line tool:

* 7-Zip   - ``7z`` / ``7zz`` (Linux, macOS), ``7z.exe`` (Windows,
  ``winget install --id 7zip.7zip``). Preferred: one tool for every format.
* UnRAR   - RARLAB ``unrar`` / ``UnRAR.exe`` (RAR only, best RAR fidelity).
* unar    - The Unarchiver CLI (RAR incl. old solid RAR3; Linux/macOS).
* bsdtar  - libarchive (RAR without passwords/solid; Windows 10+ ships it as
  ``C:\\Windows\\System32\\tar.exe``).

Overrides: ``ANALYSER_7Z``, ``ANALYSER_UNRAR``, ``ANALYSER_UNAR``,
``ANALYSER_BSDTAR`` (full path to the executable). ``ANALYSER_NO_EXTERNAL_TOOLS=1``
disables all of them (tests / locked-down machines).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading

WIN = os.name == "nt"
_CREATE_NO_WINDOW = 0x08000000 if WIN else 0
_LOCK = threading.Lock()
_CACHE: dict = {}

INSTALL_HINT_7Z = ("install 7-Zip (Windows: winget install --id 7zip.7zip; "
                   "Linux: apt install 7zip 7zip-rar / p7zip-full)")
INSTALL_HINT_RAR = ("install 7-Zip (Windows: winget install --id 7zip.7zip) or UnRAR "
                    "(Linux: apt install 7zip-rar, unrar or unar) and the 'rarfile' Python package")


def disabled() -> bool:
    return os.environ.get("ANALYSER_NO_EXTERNAL_TOOLS", "").strip().lower() in ("1", "true", "yes")


def reset_cache():
    with _LOCK:
        _CACHE.clear()


def _run(cmd: list[str], timeout: float = 30, input_bytes: bytes | None = None) -> tuple[int, bytes]:
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           stdin=subprocess.DEVNULL if input_bytes is None else None,
                           input=input_bytes, timeout=timeout, creationflags=_CREATE_NO_WINDOW)
        return p.returncode, p.stdout or b""
    except (OSError, subprocess.SubprocessError, ValueError):
        return -1, b""


def _win_dirs() -> list[str]:
    out = []
    for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        v = os.environ.get(var)
        if v:
            out.append(v)
            if var == "LOCALAPPDATA":
                out.append(os.path.join(v, "Programs"))
    out += [r"C:\Program Files", r"C:\Program Files (x86)"]
    seen, res = set(), []
    for d in out:
        k = d.lower()
        if k not in seen:
            seen.add(k)
            res.append(d)
    return res


def _candidates(env: str, names: list[str], win_rel: list[str], extra: list[str] = ()) -> list[str]:
    c = []
    v = os.environ.get(env)
    if v:
        c.append(v.strip().strip('"'))
    for n in names:
        p = shutil.which(n)
        if p:
            c.append(p)
    if WIN:
        for d in _win_dirs():
            for rel in win_rel:
                c.append(os.path.join(d, rel))
        scoop = os.path.join(os.path.expanduser("~"), "scoop", "shims")
        for n in names:
            c.append(os.path.join(scoop, n + (".exe" if not n.endswith(".exe") else "")))
        choco = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "chocolatey", "bin")
        for n in names:
            c.append(os.path.join(choco, n if n.endswith(".exe") else n + ".exe"))
    else:
        for d in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", "/usr/lib/p7zip", "/usr/lib/7zip"):
            for n in names:
                c.append(os.path.join(d, n))
    c += list(extra)
    res, seen = [], set()
    for p in c:
        if p and p not in seen and os.path.isfile(p):
            seen.add(p)
            res.append(p)
    return res


# ---------------------------------------------------------------- detection
def _probe_7z(path: str) -> dict | None:
    rc, out = _run([path, "i"], timeout=20)
    if rc != 0 or b"7-Zip" not in out:
        return None
    txt = out.decode("utf-8", "replace")
    ver = re.search(r"7-Zip(?: \[\d+\])?(?: \(\w+\))? ([\d.]+)", txt)
    # RAR decoding needs the Rar codecs (ids 40301..40305); Debian/Ubuntu ship them in '7zip-rar'.
    rar = bool(re.search(r"\b4030[35]\b", txt))
    formats = set(m.lower() for m in re.findall(r"^\s*\d*\s+[.A-Z]{3,}\S*\s+(\w+)", txt, re.M))
    return {"path": path, "version": ver.group(1) if ver else None, "rar": rar, "formats": formats}


def find_7z() -> dict | None:
    """{'path','version','rar': bool,'formats': set} or None."""
    if disabled():
        return None
    with _LOCK:
        if "7z" in _CACHE:
            return _CACHE["7z"]
    best = None
    for p in _candidates("ANALYSER_7Z", ["7z", "7zz", "7za", "7z.exe", "7zz.exe"],
                         [r"7-Zip\7z.exe", r"7-Zip-Zstandard\7z.exe", r"NanaZip\7z.exe",
                          r"PeaZip\res\bin\7z\7z.exe"]):
        info = _probe_7z(p)
        if info and (best is None or (info["rar"] and not best["rar"])):
            best = info
            if info["rar"]:
                break
    with _LOCK:
        _CACHE["7z"] = best
    return best


def find_unrar() -> str | None:
    """RARLAB UnRAR only (unrar-free cannot do RAR5/solid and is ignored)."""
    if disabled():
        return None
    with _LOCK:
        if "unrar" in _CACHE:
            return _CACHE["unrar"]
    found = None
    for p in _candidates("ANALYSER_UNRAR", ["unrar", "UnRAR.exe", "unrar-nonfree"],
                         [r"WinRAR\UnRAR.exe", r"WinRAR\Rar.exe"]):
        rc, out = _run([p], timeout=10)
        low = out.lower()
        if b"unrar-free" in low:
            continue
        if b"alexander roshal" in low or (b"unrar" in low and b"<command>" in low):
            found = p
            break
    with _LOCK:
        _CACHE["unrar"] = found
    return found


def find_unar() -> str | None:
    if disabled():
        return None
    with _LOCK:
        if "unar" in _CACHE:
            return _CACHE["unar"]
    found = None
    for p in _candidates("ANALYSER_UNAR", ["unar", "unar.exe"], [r"unar\unar.exe"]):
        rc, out = _run([p, "-version"], timeout=10)
        if rc == 0:
            found = p
            break
    with _LOCK:
        _CACHE["unar"] = found
    return found


def find_bsdtar() -> str | None:
    if disabled():
        return None
    with _LOCK:
        if "bsdtar" in _CACHE:
            return _CACHE["bsdtar"]
    found = None
    extra = [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe")] if WIN else []
    for p in _candidates("ANALYSER_BSDTAR", ["bsdtar"], [], extra):
        rc, out = _run([p, "--version"], timeout=10)
        if rc == 0 and b"libarchive" in out:
            found = p
            break
    with _LOCK:
        _CACHE["bsdtar"] = found
    return found


def find_readpst() -> str | None:
    if disabled():
        return None
    with _LOCK:
        if "readpst" in _CACHE:
            return _CACHE["readpst"]
    found = None
    for p in _candidates("ANALYSER_READPST", ["readpst"], []):
        rc, out = _run([p, "-V"], timeout=10)
        if b"ReadPST" in out or b"readpst" in out.lower():
            found = p
            break
    with _LOCK:
        _CACHE["readpst"] = found
    return found


def rar_backends() -> list[tuple[str, str]]:
    """Usable RAR extraction tools in order of preference: [(kind, path)]."""
    out = []
    u = find_unrar()
    if u:
        out.append(("unrar", u))
    z = find_7z()
    if z and z["rar"]:
        out.append(("7z", z["path"]))
    a = find_unar()
    if a:
        out.append(("unar", a))
    b = find_bsdtar()
    if b:
        out.append(("bsdtar", b))
    return out


def configure_rarfile(rarfile_mod) -> tuple[str, str] | None:
    """Point the 'rarfile' package at the best tool; returns (kind, path) or None."""
    with _LOCK:
        if "rarfile_cfg" in _CACHE:
            return _CACHE["rarfile_cfg"]
    chosen = None
    for kind, path in rar_backends():
        try:
            if kind == "unrar":
                rarfile_mod.UNRAR_TOOL = path
                rarfile_mod.tool_setup(unrar=True, unar=False, bsdtar=False, sevenzip=False, sevenzip2=False,
                                       force=True)
            elif kind == "7z":
                rarfile_mod.SEVENZIP_TOOL = path
                rarfile_mod.tool_setup(unrar=False, unar=False, bsdtar=False, sevenzip=True, sevenzip2=False,
                                       force=True)
            elif kind == "unar":
                rarfile_mod.UNAR_TOOL = path
                rarfile_mod.tool_setup(unrar=False, unar=True, bsdtar=False, sevenzip=False, sevenzip2=False,
                                       force=True)
            else:
                rarfile_mod.BSDTAR_TOOL = path
                rarfile_mod.tool_setup(unrar=False, unar=False, bsdtar=True, sevenzip=False, sevenzip2=False,
                                       force=True)
            chosen = (kind, path)
            break
        except Exception:
            continue
    with _LOCK:
        _CACHE["rarfile_cfg"] = chosen
    return chosen


def status() -> dict:
    """Tool availability summary (for diagnostics / the system page)."""
    z = find_7z()
    try:
        import rarfile  # noqa: F401
        have_rarfile = True
    except ImportError:
        have_rarfile = False
    try:
        import pypff  # noqa: F401
        have_pypff = True
    except ImportError:
        have_pypff = False
    return {
        "7z": {"path": z["path"], "version": z["version"], "rar_codec": z["rar"]} if z else None,
        "unrar": find_unrar(), "unar": find_unar(), "bsdtar": find_bsdtar(), "readpst": find_readpst(),
        "rarfile": have_rarfile, "pypff": have_pypff,
        "rar_backend": (rar_backends() or [(None, None)])[0][0],
    }


# ---------------------------------------------------------------- 7-Zip CLI
class SevenZipError(Exception):
    pass


class WrongPassword(SevenZipError):
    pass


def _pw_arg(pw: str | None) -> str:
    return "-p" + (pw or "")


def list_7z(exe: str, path: str, pw: str | None = None, timeout: float = 600) -> tuple[dict, list[dict]]:
    """`7z l -slt`: returns (archive_props, entries). Raises WrongPassword / SevenZipError."""
    rc, out = _run([exe, "l", "-slt", "-sccUTF-8", "-scsUTF-8", _pw_arg(pw), "--", path], timeout=timeout)
    txt = out.decode("utf-8", "replace")
    low = txt.lower()
    if "wrong password" in low or "can not open encrypted archive" in low or "cannot open encrypted" in low:
        raise WrongPassword("encrypted archive headers (wrong or missing password)")
    if rc not in (0, 1) or "----------" not in txt:
        msg = " ".join(ln.strip() for ln in txt.splitlines() if "ERROR" in ln.upper() or "Can not open" in ln)
        raise SevenZipError(msg[:300] or f"7z exit code {rc}")
    head, _, body = txt.partition("\n----------\n")
    arch = {}
    for ln in head.split("\n--\n", 1)[-1].splitlines():
        k, sep, v = ln.partition(" = ")
        if sep:
            arch[k.strip()] = v.strip()
    entries = []
    for block in re.split(r"\r?\n\r?\n", body):
        e = {}
        for ln in block.splitlines():
            k, sep, v = ln.partition(" = ")
            if sep:
                e[k.strip()] = v.strip()
            elif ln.endswith(" ="):
                e[ln[:-2].strip()] = ""
        if e.get("Path") is not None:
            entries.append(e)
    return arch, entries


def is_dir_entry(e: dict) -> bool:
    return e.get("Folder") == "+" or e.get("Attributes", "").strip().startswith("D")


def extract_7z(exe: str, path: str, outdir: str, pw: str | None = None, exclude: list[str] | None = None,
               include: list[str] | None = None, timeout: float = 3600) -> tuple[int, str]:
    cmd = [exe, "x", "-y", "-bso0", "-bsp0", "-sccUTF-8", "-scsUTF-8", f"-o{outdir}", _pw_arg(pw)]
    lists = []
    for flag, names in (("-x", exclude), ("-i", include)):
        if names:
            fd, lst = tempfile.mkstemp(prefix="l-", suffix=".lst", dir=os.path.dirname(outdir) or None)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(names))
            lists.append(lst)
            cmd.append(f"{flag}@{lst}")
    cmd += ["--", path]
    try:
        rc, out = _run(cmd, timeout=timeout)
    finally:
        for lst in lists:
            try:
                os.remove(lst)
            except OSError:
                pass
    return rc, out.decode("utf-8", "replace")


def extract_rar_cli(kind: str, exe: str, path: str, outdir: str, pw: str | None,
                    timeout: float = 3600) -> tuple[int, str]:
    """Bulk-extract a RAR (all volumes) with the given backend."""
    if kind == "7z":
        return extract_7z(exe, path, outdir, pw, timeout=timeout)
    if kind == "unrar":
        cmd = [exe, "x", "-y", "-idq", "-o+", ("-p" + pw) if pw else "-p-", "--", path, outdir + os.sep]
    elif kind == "unar":
        cmd = [exe, "-q", "-f", "-D", "-o", outdir] + (["-p", pw] if pw else []) + [path]
    else:  # bsdtar
        if pw:
            return 1, "bsdtar cannot decrypt RAR"
        cmd = [exe, "-x", "-f", path, "-C", outdir]
    rc, out = _run(cmd, timeout=timeout)
    return rc, out.decode("utf-8", "replace")

