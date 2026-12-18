"""plugin.json validation, API-version compatibility, package hashing and package safety checks.

A plugin package is a folder (or a .zip of one) with ``plugin.json`` at its root (a .zip may also hold exactly one
top-level folder that contains it) and the Python module(s) of the plugin. Packages may hold data files (JSON, CSV,
text, images ...); native code (.so / .pyd / .dll / .exe / ...), compiled bytecode and links are refused.

The package SHA-256 is computed over the sorted lines ``"<relpath>\\t<size>\\t<sha256>\\n"`` of every file in the
package (forward slashes, ``__pycache__`` and the install record excluded) - the same scheme as the evidence
manifest, so the value is reproducible from the files alone with any SHA-256 tool.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import stat
import zipfile

from . import api

MANIFEST = "plugin.json"
INSTALL_RECORD = ".install.json"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,3}(?:[-+][A-Za-z0-9.]+)?$")
MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FORBIDDEN_EXT = {".so", ".pyd", ".dll", ".dylib", ".exe", ".com", ".bat", ".cmd", ".ps1", ".sh", ".msi", ".jar",
                 ".pyc", ".pyo", ".scr", ".vbs", ".js", ".lnk", ".app"}
IGNORED_DIRS = {"__pycache__", ".git", ".svn", ".hg"}
IGNORED_FILES = {".DS_Store", "Thumbs.db", INSTALL_RECORD}
MAX_FILES = 500
MAX_TOTAL = 50 * 1024 * 1024
MAX_FILE = 20 * 1024 * 1024
DEFAULT_TIMEOUT = {"parser": 60, "enricher": 600, "report": 300, "action": 300}
MAX_TIMEOUT = {"parser": 600, "enricher": 3600, "report": 1800, "action": 1800}
DEFAULT_MEMORY_MB = 1024
MAX_MEMORY_MB = 4096
MATCH_KEYS = ("ext", "mime", "name", "path", "magic")


class PackageError(ValueError):
    """The package cannot be installed / loaded (message is shown to the examiner)."""


# ----------------------------------------------------------------------------------------- versions
def parse_api_version(v) -> tuple[int, int] | None:
    m = re.match(r"^\s*(\d+)(?:\.(\d+))?\s*$", str(v if v is not None else ""))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2) or 0)


def api_compatible(v) -> tuple[bool, str]:
    pv = parse_api_version(v)
    if pv is None:
        return False, f"api_version {v!r} is not MAJOR.MINOR (this product provides plugin API {api.API_VERSION})"
    if pv[0] != api.API_MAJOR:
        return False, (f"written for plugin API {pv[0]}.x; this product provides {api.API_VERSION} "
                       f"(major versions differ - the plugin must be updated)")
    if pv[1] > api.API_MINOR:
        return False, (f"needs plugin API {pv[0]}.{pv[1]}; this product provides {api.API_VERSION} "
                       "(update Case Analyser)")
    return True, ""


# ----------------------------------------------------------------------------------------- manifest
def _strs(v, key, errs, lower=False, limit=100) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
        errs.append(f"match.{key} must be a list of non-empty strings")
        return []
    out = [x.strip().lower() if lower else x.strip() for x in v][:limit]
    return out


def _magic(v, errs) -> list[dict]:
    out = []
    for m in v or []:
        if isinstance(m, str):
            m = {"offset": 0, "hex": m}
        if not isinstance(m, dict):
            errs.append("match.magic entries must be hex strings or {offset, hex} / {offset, text}")
            continue
        off = m.get("offset", 0)
        if not isinstance(off, int) or off < 0 or off > 65536:
            errs.append("match.magic offset must be 0..65536")
            continue
        if "hex" in m:
            try:
                b = bytes.fromhex(str(m["hex"]).replace(" ", ""))
            except ValueError:
                errs.append(f"match.magic hex {m['hex']!r} is not hexadecimal")
                continue
        elif "text" in m:
            b = str(m["text"]).encode("utf-8")
        else:
            errs.append("match.magic entries need 'hex' or 'text'")
            continue
        if not 1 <= len(b) <= 64:
            errs.append("match.magic signatures must be 1..64 bytes")
            continue
        out.append({"offset": off, "hex": b.hex()})
    return out


def validate(m) -> tuple[dict, list[str], list[str]]:
    """(normalised manifest, errors, warnings)."""
    errs: list[str] = []
    warns: list[str] = []
    if not isinstance(m, dict):
        return {}, ["plugin.json must contain a JSON object"], []
    n: dict = {}
    pid = m.get("id")
    if not isinstance(pid, str) or not ID_RE.match(pid):
        errs.append("id must be 2-64 characters: lower-case letters, digits, '.', '_' or '-' (e.g. 'acme-applog')")
    n["id"] = pid if isinstance(pid, str) else ""
    name = " ".join(str(m.get("name") or "").split())[:100]
    if not name:
        errs.append("name is required")
    n["name"] = name
    ver = str(m.get("version") or "")
    if not VERSION_RE.match(ver):
        errs.append("version must look like 1.0 or 1.2.3")
    n["version"] = ver
    n["author"] = " ".join(str(m.get("author") or "").split())[:200]
    if not n["author"]:
        errs.append("author is required (who is responsible for this code)")
    n["description"] = str(m.get("description") or "")[:2000]
    ok, why = api_compatible(m.get("api_version"))
    if not ok:
        errs.append(why)
    n["api_version"] = str(m.get("api_version") or "")
    kind = m.get("kind")
    if kind not in api.KINDS:
        errs.append(f"kind must be one of: {', '.join(api.KINDS)}")
    n["kind"] = kind if kind in api.KINDS else ""
    entry = m.get("entry") or "plugin"
    if not isinstance(entry, str) or not all(MODULE_RE.match(x) for x in entry.split(".")):
        errs.append("entry must be a module name such as 'plugin' (file plugin.py in the package)")
        entry = "plugin"
    n["entry"] = entry

    # permissions: list of names or {name: bool}; network is never allowed
    perms_in = m.get("permissions") or []
    if isinstance(perms_in, dict):
        if perms_in.get("network"):
            errs.append("network access is never permitted for plugins (permissions.network must be false)")
        unknown = [k for k in perms_in if k not in api.PERMISSIONS and k != "network"]
        perms = [k for k in api.PERMISSIONS if perms_in.get(k) is True]
    elif isinstance(perms_in, list):
        if "network" in perms_in:
            errs.append("network access is never permitted for plugins (remove 'network' from permissions)")
        unknown = [k for k in perms_in if k not in api.PERMISSIONS and k != "network"]
        perms = [k for k in api.PERMISSIONS if k in perms_in]
    else:
        errs.append("permissions must be a list such as [\"read_items\", \"write_artifacts\"]")
        unknown, perms = [], []
    if unknown:
        errs.append(f"unknown permission(s): {', '.join(map(str, unknown))} (allowed: {', '.join(api.PERMISSIONS)})")
    n["permissions"] = perms
    n["network"] = False

    if n["kind"] == "parser":
        for need in ("read_items", "write_artifacts"):
            if need not in perms:
                errs.append(f"a parser plugin needs the '{need}' permission")
        mt = m.get("match")
        if not isinstance(mt, dict):
            errs.append("a parser plugin needs 'match' (ext / mime / name / path / magic)")
            mt = {}
        nm = {"ext": [x.lstrip(".") for x in _strs(mt.get("ext"), "ext", errs, lower=True)],
              "mime": _strs(mt.get("mime"), "mime", errs, lower=True),
              "name": _strs(mt.get("name"), "name", errs), "path": _strs(mt.get("path"), "path", errs),
              "magic": _magic(mt.get("magic"), errs)}
        if not any(nm[k] for k in MATCH_KEYS) and mt is not None and not errs:
            errs.append("match needs at least one of ext / mime / name / path / magic")
        mx = mt.get("max_size_mb", 256)
        if not isinstance(mx, (int, float)) or not 0 < mx <= 16384:
            errs.append("match.max_size_mb must be 1..16384")
            mx = 256
        nm["max_size_mb"] = mx
        n["match"] = nm
    elif m.get("match"):
        warns.append("'match' is only used by parser plugins")

    st = m.get("settings") or {}
    if not isinstance(st, dict) or not all(isinstance(k, str) and (v is None or isinstance(v, (str, int, float, bool)))
                                           for k, v in st.items()):
        errs.append("settings must be an object of simple values (text, number, true/false)")
        st = {}
    n["settings"] = dict(sorted(st.items()))

    lim = m.get("limits") or {}
    k = n["kind"] or "parser"
    t = lim.get("timeout_s", DEFAULT_TIMEOUT[k]) if isinstance(lim, dict) else DEFAULT_TIMEOUT[k]
    if not isinstance(t, (int, float)) or t <= 0:
        errs.append("limits.timeout_s must be a positive number")
        t = DEFAULT_TIMEOUT[k]
    if t > MAX_TIMEOUT[k]:
        warns.append(f"limits.timeout_s capped at {MAX_TIMEOUT[k]} s")
        t = MAX_TIMEOUT[k]
    mem = lim.get("memory_mb", DEFAULT_MEMORY_MB) if isinstance(lim, dict) else DEFAULT_MEMORY_MB
    if not isinstance(mem, int) or mem < 64:
        errs.append("limits.memory_mb must be an integer >= 64")
        mem = DEFAULT_MEMORY_MB
    if mem > MAX_MEMORY_MB:
        warns.append(f"limits.memory_mb capped at {MAX_MEMORY_MB}")
        mem = MAX_MEMORY_MB
    n["limits"] = {"timeout_s": float(t), "memory_mb": mem}
    roi = m.get("run_on_ingest")
    n["run_on_ingest"] = (n["kind"] in ("parser", "enricher")) if roi is None else (bool(roi) and n["kind"] in
                                                                                       ("parser", "enricher"))
    if n["kind"] == "action":
        n["label"] = " ".join(str(m.get("label") or n["name"]).split())[:80]
    return n, errs, warns


# ----------------------------------------------------------------------------------------- matching
def matches(match: dict, item: dict, head: bytes | None) -> bool:
    """Every group that is given must match (AND); any value inside a group may match (OR).
    ``head`` = first bytes of the item (None = not read yet: magic is then treated as 'maybe')."""
    if not match:
        return False
    size = item.get("size") or 0
    if size > match.get("max_size_mb", 256) * 1024 * 1024:
        return False
    if match.get("ext") and (item.get("ext") or "").lower() not in match["ext"]:
        return False
    if match.get("mime"):
        mime = (item.get("mime") or "").lower()
        if not any(fnmatch.fnmatchcase(mime, pat) for pat in match["mime"]):
            return False
    if match.get("name"):
        nm = (item.get("name") or "").lower()
        if not any(fnmatch.fnmatchcase(nm, pat.lower()) for pat in match["name"]):
            return False
    if match.get("path"):
        pth = (item.get("path") or "").replace("\\", "/").lower()
        if not any(fnmatch.fnmatchcase(pth, pat.lower()) for pat in match["path"]):
            return False
    if match.get("magic") and head is not None:
        ok = False
        for mg in match["magic"]:
            sig = bytes.fromhex(mg["hex"])
            if head[mg["offset"]:mg["offset"] + len(sig)] == sig:
                ok = True
                break
        if not ok:
            return False
    return True


def magic_span(match: dict) -> int:
    return max((m["offset"] + len(m["hex"]) // 2 for m in match.get("magic") or []), default=0)


# ----------------------------------------------------------------------------------------- packages
def _file_sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def package_files(root: str) -> list[tuple[str, str]]:
    """(relpath with '/', absolute path) of the package's files, sorted; raises PackageError on unsafe content."""
    out = []
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for d in dirnames:
            if os.path.islink(os.path.join(dirpath, d)):
                raise PackageError(f"links are not allowed in a plugin package: {d}")
        for fn in sorted(filenames):
            if fn in IGNORED_FILES:
                continue
            p = os.path.join(dirpath, fn)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise PackageError(f"only regular files are allowed in a plugin package: {rel}")
            ext = os.path.splitext(fn)[1].lower()
            if ext in FORBIDDEN_EXT:
                raise PackageError(f"{rel}: native code, scripts and compiled files ({ext}) are not allowed - "
                                   "a plugin package holds Python source and data files only")
            if st.st_size > MAX_FILE:
                raise PackageError(f"{rel} is larger than {MAX_FILE // (1024 * 1024)} MB")
            total += st.st_size
            out.append((rel, p))
            if len(out) > MAX_FILES:
                raise PackageError(f"a plugin package may hold at most {MAX_FILES} files")
    if total > MAX_TOTAL:
        raise PackageError(f"the package is larger than {MAX_TOTAL // (1024 * 1024)} MB")
    out.sort(key=lambda x: x[0])
    return out


def package_sha256(root: str) -> tuple[str, list[dict]]:
    """(package SHA-256, file list [{path, size, sha256}])."""
    files = []
    h = hashlib.sha256()
    for rel, p in package_files(root):
        sha = _file_sha(p)
        size = os.path.getsize(p)
        files.append({"path": rel, "size": size, "sha256": sha})
        h.update(f"{rel}\t{size}\t{sha}\n".encode("utf-8"))
    return h.hexdigest(), files


def safe_extract(zip_path: str, dst: str) -> None:
    """Extract a .zip with zip-slip, link, size and count checks."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as e:
        raise PackageError(f"not a readable .zip file: {e}") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES * 2:
            raise PackageError(f"a plugin package may hold at most {MAX_FILES} files")
        total = 0
        root = os.path.realpath(dst)
        for zi in infos:
            name = zi.filename.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or any(x == ".." for x in name.split("/")):
                raise PackageError(f"unsafe path in .zip: {zi.filename}")
            mode = (zi.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise PackageError(f"links are not allowed in a plugin package: {zi.filename}")
            if zi.is_dir():
                continue
            if zi.file_size > MAX_FILE:
                raise PackageError(f"{zi.filename} is larger than {MAX_FILE // (1024 * 1024)} MB")
            total += zi.file_size
            if total > MAX_TOTAL:
                raise PackageError(f"the package is larger than {MAX_TOTAL // (1024 * 1024)} MB")
            target = os.path.realpath(os.path.join(root, *name.split("/")))
            if not target.startswith(root + os.sep):
                raise PackageError(f"unsafe path in .zip: {zi.filename}")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(zi) as src, open(target, "wb") as out:
                left = MAX_FILE + 1
                while True:
                    b = src.read(1024 * 1024)
                    if not b:
                        break
                    left -= len(b)
                    if left < 0:
                        raise PackageError(f"{zi.filename} is larger than declared")
                    out.write(b)


def find_root(staged: str) -> str:
    """Folder holding plugin.json: the staging folder itself or its single top-level sub-folder."""
    if os.path.isfile(os.path.join(staged, MANIFEST)):
        return staged
    entries = [e for e in os.listdir(staged) if e not in IGNORED_FILES and e != "__MACOSX"]
    if len(entries) == 1 and os.path.isdir(os.path.join(staged, entries[0])) and \
            os.path.isfile(os.path.join(staged, entries[0], MANIFEST)):
        return os.path.join(staged, entries[0])
    raise PackageError("plugin.json not found at the root of the package")


def check_sources(root: str, entry: str) -> list[str]:
    """Syntax-check every .py file (compile only - nothing is executed). Returns error messages."""
    errs = []
    mod_path = os.path.join(root, *entry.split(".")) + ".py"
    pkg_path = os.path.join(root, *entry.split("."), "__init__.py")
    if not (os.path.isfile(mod_path) or os.path.isfile(pkg_path)):
        errs.append(f"entry module {entry!r} not found (expected {entry.replace('.', '/')}.py in the package)")
    for rel, p in package_files(root):
        if rel.endswith(".py"):
            try:
                with open(p, "rb") as f:
                    compile(f.read(), rel, "exec", dont_inherit=True)
            except (SyntaxError, ValueError) as e:
                errs.append(f"{rel}: syntax error: {e}")
    return errs
