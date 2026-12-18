"""Single-file evidence (mobile extractions) and iTunes / Finder backup folders as evidence (docs/MOBILE.md).

A mobile extraction often arrives as ONE file: a Cellebrite ``.ufdr`` report package or ``.clbx`` extraction, a
``.ufd`` / ``.ufdx`` descriptor (with the extraction ZIPs it names beside it), an Android ``adb backup`` (``.ab``),
an Oxygen ``.ofb`` / ``.ofbx`` backup (when its importer recognises it) or a full-file-system ``.zip`` / ``.tar``
(GrayKey, Elcomsoft, UFED, ...). Such a file is evidence on its own:

* ``evidence.source_root`` is the file itself; ``evidence.options.kind`` is ``'file'``.
* The ingest scan (analyser/ingest/job.py ``Ingestor._scan_file``) adds the file - and, for a UFD / UFDX descriptor,
  every extraction file it names that lies beside it - as top-level items with paths relative to the file's folder.
  The normal container machinery then expands them (device paths, UFD re-rooting, decryption with case passwords).
* Every acquisition file is hashed by the normal processing (MD5 / SHA-1 / SHA-256 of top-level items); the hashes
  are copied into ``evidence_source.files`` at the end and are part of the evidence manifest hash.
* Kind is detected by CONTENT (analyser/extract/sniff.py). The extension is used only to name formats that are not
  supported yet (XRY / Belkasoft / AXIOM native files) so the user gets a clear message.

An iTunes / Finder backup is a FOLDER (``Manifest.plist`` + ``Manifest.db`` + hashed files): the user picks the
folder or its ``Manifest.plist``; it is added as ordinary folder evidence flagged as a mobile backup.
"""
from __future__ import annotations

import json
import os
import re
import tarfile
import time
import zipfile

from .options import fs_path

# Native files of other tools: recognised by extension ONLY to explain that they are not supported yet.
UNSUPPORTED_EXT = {
    ".xry": "MSAB XRY", ".xrep": "MSAB XRY",
    ".bec": "Belkasoft Evidence Center", ".belk": "Belkasoft Evidence Center",
    ".mfdb": "Magnet AXIOM",
}
UNSUPPORTED_MESSAGE = ("XRY/Belkasoft/AXIOM native files are not supported yet \u2014 export from that tool as UFDR "
                       "or a file-system ZIP/TAR, or add the extraction folder")
OXYGEN_EXT = {".ofb", ".ofbx", ".ofbr"}
OXYGEN_UNKNOWN = ("This Oxygen Forensic backup was not recognised by its content (it may be encrypted or a format "
                  "version this tool does not read yet). Export it from Oxygen as UFDR or a file-system ZIP/TAR, or "
                  "add the extraction folder.")

LABELS = {
    "ufdr": "Cellebrite UFDR report package", "clbx": "Cellebrite CLBX extraction",
    "ufd": "Cellebrite UFD extraction descriptor", "ufdx": "Cellebrite UFDX evidence collection",
    "adb_backup": "Android ADB backup", "itunes_backup": "iTunes / Finder backup (zipped)",
    "itunes_manifest": "iTunes / Finder backup", "itunes_folder": "iTunes / Finder backup folder",
    "oxygen": "Oxygen Forensic backup", "oxygen_backup": "Oxygen Forensic backup", "ofb": "Oxygen Forensic backup",
    "huawei_zip": "Huawei / Honor backup (zipped)", "huawei_backup": "Huawei / Honor backup (zipped)", "huawei_info": "Huawei / Honor backup",
    "huawei_backup_folder": "Huawei / Honor backup folder",
    "zip": "ZIP archive", "tar": "TAR archive", "gzip": "GZIP archive",
}
MOBILE_KINDS = {"ufdr", "clbx", "ufd", "ufdx", "adb_backup", "itunes_backup", "itunes_manifest", "itunes_folder",
                "huawei_zip", "huawei_info", "huawei_backup", "huawei_backup_info", "huawei_backup_folder"}
MAX_MEMBERS_COUNT = 2_000_000
REPORT_HEAD = 4 * 1024 * 1024


def is_mobile_kind(kind: str | None) -> bool:
    return bool(kind) and (kind in MOBILE_KINDS or kind.startswith("oxygen") or kind.startswith("ofb"))


# ================================================================================================ helpers
def is_file_evidence(con, ev_id: int) -> bool:
    try:
        r = con.execute("SELECT kind FROM evidence_source WHERE evidence_id=?", (ev_id,)).fetchone()
    except Exception:  # noqa: BLE001 - table missing in an old case
        return False
    return r is not None and r[0] == "file"


def source_base(con, ev_id: int, root: str | None) -> str | None:
    """Folder that top-level item paths (``ev<N>:/<rel>``) are relative to: the evidence folder, or the folder of a
    single-file evidence (a descriptor's siblings are there too)."""
    if root and is_file_evidence(con, ev_id):
        return os.path.dirname(os.path.abspath(root))
    return root


def evidence_source(con, ev_id: int) -> dict | None:
    try:
        r = con.execute("SELECT kind, path, container, mobile, probe, files, hashed_at FROM evidence_source "
                        "WHERE evidence_id=?", (ev_id,)).fetchone()
    except Exception:  # noqa: BLE001
        return None
    if r is None:
        return None
    return {"kind": r[0], "path": r[1], "container": r[2], "mobile": bool(r[3]),
            "probe": _jl(r[4], {}), "files": _jl(r[5], []), "hashed_at": r[6]}


def evidence_sources(con) -> dict[int, dict]:
    try:
        ids = [r[0] for r in con.execute("SELECT evidence_id FROM evidence_source")]
    except Exception:  # noqa: BLE001
        return {}
    return {i: evidence_source(con, i) for i in ids}


def _jl(s, d):
    try:
        return json.loads(s) if s else d
    except (TypeError, ValueError):
        return d


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def backup_folder_of(path: str) -> str | None:
    """An iTunes / Finder backup folder (or its Manifest.plist) -> the folder, else None."""
    p = os.path.abspath(path)
    if os.path.isfile(fs_path(p)) and os.path.basename(p).lower() == "manifest.plist":
        p = os.path.dirname(p)
    if not os.path.isdir(fs_path(p)):
        return None
    names = {n.lower() for n in _listdir(p)}
    if "manifest.plist" in names and ("manifest.db" in names or "manifest.mbdb" in names):
        return p
    return None


def huawei_folder_of(path: str) -> str | None:
    """A Huawei HiSuite / KoBackup backup folder (or its info.xml) -> the folder, else None (by content:
    analyser/ingest/logical/huawei_backup.py is_info_xml)."""
    p = os.path.abspath(path)
    if os.path.isfile(fs_path(p)) and os.path.basename(p).lower() == "info.xml":
        p = os.path.dirname(p)
    if not os.path.isdir(fs_path(p)):
        return None
    info = next((n for n in _listdir(p) if n.lower() == "info.xml"), None)
    if info is None:
        return None
    try:
        with open(fs_path(os.path.join(p, info)), "rb") as f:
            head = f.read(65536)
    except OSError:
        return None
    try:
        from .logical.huawei_backup import is_info_xml
    except ImportError:
        return None
    return p if is_info_xml(head) else None


def _huawei_device(folder: str) -> dict:
    try:
        info = next(n for n in _listdir(folder) if n.lower() == "info.xml")
        with open(fs_path(os.path.join(folder, info)), "rb") as f:
            text = f.read(65536).decode("utf-8", "replace")
    except (OSError, StopIteration):
        return {}
    out = {"platform": "android", "make": "Huawei"}
    for k, tags in (("model", ("model", "productmodel", "devicename")), ("os_version", ("osversion", "romversion",
                                                                                         "version"))):
        for t in tags:
            m = re.search(rf"<{t}>([^<]{{1,120}})</{t}>", text, re.I) or \
                re.search(rf'name="{t}"[^>]*>\s*<value>([^<]{{1,120}})<', text, re.I)
            if m:
                out[k] = m.group(1).strip()
                break
    return out


def vendor_guidance(path: str) -> dict | None:
    """Guidance for formats this tool cannot parse (analyser/ingest/logical/vendor_guide.py, when present)."""
    try:
        from .logical.vendor_guide import identify_vendor_file  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        r = identify_vendor_file(path, os.path.basename(path))
    except TypeError:
        try:
            with open(fs_path(path), "rb") as f:
                r = identify_vendor_file(f.read(65536), os.path.basename(path))
        except Exception:  # noqa: BLE001
            return None
    except Exception:  # noqa: BLE001
        return None
    return r if isinstance(r, dict) and r.get("vendor") else None


def _listdir(p: str) -> list[str]:
    try:
        return os.listdir(fs_path(p))
    except OSError:
        return []


# ================================================================================================ detection
def detect_kind(path: str) -> tuple[str | None, object]:
    """(container kind by content, TypeInfo) of a single file."""
    from analyser.extract import sniff
    with open(fs_path(path), "rb") as f:
        head = f.read(65536)
    ti = sniff(head, os.path.basename(path), lambda: open(fs_path(path), "rb"))
    kind = getattr(ti, "container", None)
    if kind == "ufd":
        from .logical.ufd import is_ufdx_head
        if is_ufdx_head(head):
            kind = "ufdx"
    return kind, ti


def referenced_files(path: str, kind: str | None) -> list[dict]:
    """Files a UFD / UFDX descriptor names (resolved beside it): [{ref, path|None, rel|None, inside, role}].
    ``inside`` = within the descriptor's folder (added as items of this evidence); outside ones are expanded by the
    descriptor itself (analyser/ingest/logical/ufd.py) but are still hashed and listed."""
    if kind not in ("ufd", "ufdx"):
        return []
    from .logical import ufd as U
    base = os.path.dirname(os.path.abspath(path))
    with open(fs_path(path), "rb") as f:
        raw = f.read(U.MAX_DESCRIPTOR)
    out: list[dict] = []
    seen: set = set()

    def add(ref: str, rbase: str, role: str):
        p = U.resolve(rbase, ref)
        if p is not None:
            p = os.path.abspath(p)
            if p in seen or p == os.path.abspath(path):
                return p
            seen.add(p)
        inside = p is not None and U._inside(p, base)
        out.append({"ref": ref, "path": p, "role": role, "inside": inside,
                    "rel": os.path.relpath(p, base).replace(os.sep, "/") if inside else None})
        return p

    if kind == "ufd":
        s = U.ufd_summary(U.parse_ufd(raw))
        for d in s["dumps"]:
            add(d["file"], base, "extraction file")
    else:
        x = U.parse_ufdx(raw)
        for e in x["extractions"]:
            up = add(e.get("Path", ""), base, "extraction descriptor")
            if up is None:
                continue
            try:
                with open(fs_path(up), "rb") as fh:
                    us = U.ufd_summary(U.parse_ufd(fh.read(U.MAX_DESCRIPTOR)))
            except Exception:  # noqa: BLE001
                continue
            for d in us["dumps"]:
                add(d["file"], os.path.dirname(up), "extraction file")
    return out


def acquisition_files(path: str, kind: str | None) -> list[dict]:
    """The files that make up a single-file evidence: the file itself + the files a descriptor names."""
    path = os.path.abspath(path)
    st = os.stat(fs_path(path))
    files = [{"rel": os.path.basename(path), "path": path, "role": "evidence file", "size": st.st_size,
              "mtime": st.st_mtime}]
    for r in referenced_files(path, kind):
        if r["path"] is None:
            files.append({"rel": None, "ref": r["ref"], "role": r["role"], "missing": True})
            continue
        try:
            s2 = os.stat(fs_path(r["path"]))
        except OSError:
            continue
        files.append({"rel": r["rel"], "path": r["path"], "ref": r["ref"], "role": r["role"], "size": s2.st_size,
                      "mtime": s2.st_mtime, "outside": not r["inside"]})
    return files


# ================================================================================================ probe
def probe(path: str, passwords: list | None = None) -> dict:
    """Cheap description of a mobile extraction (file or iTunes backup folder) for the Add-evidence wizard."""
    t0 = time.monotonic()
    path = os.path.abspath(os.path.expanduser(path))
    pws = [str(p) for p in (passwords or []) if p not in (None, "")]
    if not os.path.exists(fs_path(path)):
        raise FileNotFoundError(f"Not found: {path}")
    folder = backup_folder_of(path)
    hw = huawei_folder_of(path) if folder is None else None
    if folder is not None:
        out = _probe_itunes_folder(folder, pws)
    elif hw is not None:
        out = _probe_huawei_folder(hw, pws)
    elif os.path.isdir(fs_path(path)):
        out = {"path": path, "kind": "folder", "container": None, "mobile": False, "supported": True,
               "label": "Folder", "message": "A folder: it is added as an evidence folder (mobile extractions inside "
               "it are detected during processing)."}
    else:
        out = _probe_file(path, pws)
    out["seconds"] = round(time.monotonic() - t0, 3)
    return out


def _probe_huawei_folder(folder: str, pws: list) -> dict:
    out = {"path": folder, "kind": "folder", "container": "huawei_backup_folder", "mobile": True, "supported": True,
           "label": LABELS["huawei_backup_folder"], "platform": "android", "size": _folder_size(folder),
           "device": {}, "extraction": {"tool": "Huawei HiSuite / KoBackup"}, "encrypted": False,
           "password_needed": False, "password_ok": None}
    try:
        from .logical.huawei_backup import probe_folder
        r = probe_folder(folder, pws)
    except Exception as e:  # noqa: BLE001 - importer missing or a damaged backup: describe what we can
        out["device"] = _huawei_device(folder)
        out["warning"] = f"Backup details not read: {type(e).__name__}: {e}"
        return out
    out["device"] = _clean(r.get("device") or {}) or _huawei_device(folder)
    out["extraction"] = _clean(r.get("extraction") or {}) or out["extraction"]
    if r.get("modules"):
        out["members"] = r["modules"]
    if r.get("encrypted"):
        out["encrypted"] = True
        ok = r.get("password_ok")
        idx = r.get("password_index")
        out["password_ok"] = ok if ok is not None else (True if idx is not None else (False if pws else None))
        out["password_needed"] = not out["password_ok"]
        if idx is not None:
            out["password_index"] = idx
    return out


def _probe_huawei_zip(path: str, out: dict):
    """info.xml of a zipped Huawei backup: device, backup details and the encryption flag (passwords are checked
    during processing)."""
    try:
        from .logical import huawei_backup as H
    except ImportError:
        return
    with zipfile.ZipFile(fs_path(path)) as zf:
        names = [i.filename for i in zf.infolist() if not i.is_dir()]
        roots = H.backup_roots(names)
        if not roots:
            return
        with zf.open(roots[0] + "info.xml") as r:
            raw = r.read(16 * 1024 * 1024)
        ini = None
        if roots[0] + "backupinfo.ini" in names:
            with zf.open(roots[0] + "backupinfo.ini") as r:
                ini = H.parse_ini(r.read(1024 * 1024))
    info = H.Info(raw)
    dev, ext = H.device_info(info, ini)
    out["device"] = {**(out.get("device") or {}), **_clean(dev)}
    out["extraction"] = {**(out.get("extraction") or {}), **_clean(ext)}
    if info.encrypted:
        out["encrypted"] = True
        out["password_needed"] = True
        out["message"] = "Encrypted Huawei backup: enter its password; it is checked when the backup is processed."


def _probe_itunes_folder(folder: str, pws: list) -> dict:
    from .logical import itunes_backup as IB
    from .logical.mobile_detect import load_plist

    def rd(n):
        try:
            with open(fs_path(os.path.join(folder, n)), "rb") as f:
                return f.read(64 * 1024 * 1024)
        except OSError:
            return None
    manifest = load_plist(rd("Manifest.plist"))
    dev, ext = IB.device_info(load_plist(rd("Info.plist")), manifest, load_plist(rd("Status.plist")))
    enc = bool(isinstance(manifest, dict) and manifest.get("IsEncrypted"))
    out = {"path": folder, "kind": "folder", "container": "itunes_folder", "mobile": True, "supported": True,
           "label": LABELS["itunes_folder"], "platform": "ios", "device": dev, "extraction": ext,
           "size": _folder_size(folder), "encrypted": enc, "password_needed": enc, "password_ok": None,
           "files": [{"rel": n, "size": _size(os.path.join(folder, n))} for n in
                     ("Manifest.plist", "Manifest.db", "Manifest.mbdb", "Info.plist", "Status.plist")
                     if os.path.isfile(fs_path(os.path.join(folder, n)))]}
    if enc and pws and isinstance(manifest, dict):
        try:
            kb, idx, _errs = IB.unlock(manifest, pws)
            out["password_ok"] = kb is not None
            if kb is not None:
                out["password_index"] = idx
                out["password_needed"] = False
        except Exception as e:  # noqa: BLE001
            out["password_error"] = f"{type(e).__name__}: {e}"
    return out


def _folder_size(folder: str, limit: float = 3.0) -> int | None:
    t = time.monotonic()
    tot = 0
    for d, _, fs in os.walk(fs_path(folder)):
        for f in fs:
            try:
                tot += os.path.getsize(os.path.join(d, f))
            except OSError:
                pass
        if time.monotonic() - t > limit:
            return None
    return tot


def _size(p: str) -> int | None:
    try:
        return os.path.getsize(fs_path(p))
    except OSError:
        return None


def _probe_file(path: str, pws: list) -> dict:
    ext = os.path.splitext(path)[1].lower()
    size = _size(path)
    base = {"path": path, "kind": "file", "size": size, "name": os.path.basename(path)}
    if ext in UNSUPPORTED_EXT:
        out = {**base, "container": None, "mobile": True, "supported": False, "tool": UNSUPPORTED_EXT[ext],
               "label": f"{UNSUPPORTED_EXT[ext]} native file", "message": UNSUPPORTED_MESSAGE}
        _apply_guidance(path, out)
        return out
    kind, ti = detect_kind(path)
    out = {**base, "container": kind, "mime": getattr(ti, "mime", None),
           "label": LABELS.get(kind or "") or (LABELS["oxygen"] if is_mobile_kind(kind) else None)
           or (getattr(ti, "mime", None) or "file"), "mobile": is_mobile_kind(kind), "supported": True,
           "encrypted": False, "password_needed": False, "password_ok": None, "device": {}, "extraction": {}}
    try:
        if kind == "ufdr":
            _probe_ufdr(path, out)
        elif kind == "clbx":
            _probe_clbx(path, out)
        elif kind in ("ufd", "ufdx"):
            _probe_ufd(path, kind, out)
        elif kind == "adb_backup":
            _probe_adb(path, out, pws)
        elif kind == "itunes_backup":
            _probe_zip(path, out, pws)
            out["platform"] = "ios"
        elif kind in ("huawei_zip", "huawei_info", "huawei_backup"):
            out["platform"] = "android"
            out["device"] = {"platform": "android", "make": "Huawei"}
            out["extraction"] = {"tool": "Huawei HiSuite / KoBackup"}
            if kind in ("huawei_zip", "huawei_backup") and zipfile.is_zipfile(fs_path(path)):
                _probe_zip(path, out, pws)
                _probe_huawei_zip(path, out)
        elif is_mobile_kind(kind):          # e.g. Oxygen (analyser/ingest/logical/oxygen.py): details at processing
            out["platform"] = None
            _oxygen_probe(path, out, pws)
        elif kind == "zip":
            _probe_zip(path, out, pws)
        elif kind in ("tar", "gzip"):
            _probe_tar(path, out)
        elif kind == "itunes_manifest":     # Manifest.plist without its backup folder
            out["message"] = "Manifest.plist without Manifest.db beside it: pick the complete backup folder."
            out["supported"] = False
        else:
            out["message"] = ("Not a mobile extraction this tool recognises by its content. It can still be added "
                              "as single-file evidence (it is processed like any other file).")
    except Exception as e:  # noqa: BLE001 - a damaged file: say so, still allow adding it
        out["warning"] = f"Could not read details: {type(e).__name__}: {str(e)[:300]}"
    if ext in OXYGEN_EXT and not is_mobile_kind(kind):
        out["mobile"] = True
        out["label"] = "Oxygen Forensic backup (not recognised)"
        out["message"] = OXYGEN_UNKNOWN
    if not kind or kind == "vendor_guide" or (kind in ("zip", "tar", "gzip") and not out.get("platform")):
        g = vendor_guidance(path)
        if g is not None and g.get("supported") is False:
            _apply_guidance(path, out, g)
    out["device"] = _clean(out.get("device") or {})
    out["extraction"] = _clean(out.get("extraction") or {})
    if out["device"].get("platform") and not out.get("platform"):
        out["platform"] = out["device"]["platform"]
    if kind in ("zip", "tar", "gzip") and out.get("platform") and ext not in OXYGEN_EXT:
        out["mobile"] = True
        out["label"] = f"{'Android' if out['platform'] == 'android' else 'iOS'} file-system dump ({LABELS[kind]})"
    try:
        out["files"] = [{k: v for k, v in f.items() if k != "path"} for f in acquisition_files(path, kind)]
    except Exception as e:  # noqa: BLE001
        out["files"] = [{"rel": os.path.basename(path), "size": size}]
        out.setdefault("warning", f"Descriptor not readable: {type(e).__name__}: {e}")
    return out


def _apply_guidance(path: str, out: dict, g: dict | None = None):
    g = g if g is not None else vendor_guidance(path)
    if not g:
        return
    out["vendor"] = {k: g.get(k) for k in ("vendor", "format", "supported", "guidance", "steps") if k in g}
    if g.get("supported") is False:
        out["supported"] = False
        out["mobile"] = True
        out["label"] = f"{g.get('vendor')} {g.get('format') or ''}".strip()
        if g.get("guidance"):
            out["message"] = g["guidance"]
        if g.get("steps"):
            out["steps"] = list(g["steps"])


def _oxygen_probe(path: str, out: dict, pws: list):
    """Use the Oxygen importer's own probe when it offers one (owned by another module; optional)."""
    try:
        from .logical import oxygen as O  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return
    fn = getattr(O, "probe", None)
    if fn is None:
        return
    try:
        info = fn(path, pws) if pws else fn(path)
    except TypeError:
        info = fn(path)
    if isinstance(info, dict):
        for k in ("device", "extraction", "encrypted", "password_needed", "password_ok", "members", "platform",
                  "message", "note", "label"):
            if info.get(k) not in (None, "", {}, []):
                out[k] = info[k]
        if info.get("note") and not out.get("message"):
            out["message"] = info["note"]


_ITEM = re.compile(rb'<item\b[^>]*\bname="([^"]+)"[^>]*>\s*(?:<!\[CDATA\[(.*?)\]\]>|([^<]*))\s*</item>', re.S)


def _probe_ufdr(path: str, out: dict):
    with zipfile.ZipFile(fs_path(path)) as zf:
        infos = zf.infolist()
        out["members"] = sum(1 for i in infos if not i.is_dir())
        out["encrypted"] = any(i.flag_bits & 1 for i in infos)
        from .logical.ufdr import _report_name
        rn = _report_name(zf)
        if rn is None:
            return
        with zf.open(rn) as r:
            head = r.read(REPORT_HEAD)
    vals: dict[str, list] = {}
    for m in _ITEM.finditer(head):
        k = m.group(1).decode("utf-8", "replace")
        v = (m.group(2) if m.group(2) is not None else m.group(3) or b"").decode("utf-8", "replace").strip()
        if v:
            vals.setdefault(k, []).append(v)
    proj = re.search(rb"<project\b([^>]*)>", head)
    pa = dict(re.findall(r'(\w+)="([^"]*)"', proj.group(1).decode("utf-8", "replace"))) if proj else {}
    exts = [dict(re.findall(r'(\w+)="([^"]*)"', x.decode("utf-8", "replace")))
            for x in re.findall(rb"<extractionInfo\b([^>]*)/?>", head)]
    g = lambda *ks: next((vals[k][0] for k in ks if vals.get(k)), None)  # noqa: E731
    os_ = g("OS Version", "Operating System", "OS")
    dev = {"make": g("Vendor", "Manufacturer", "DeviceInfoSelectedManufacturer"),
           "model": g("Model", "DeviceInfoSelectedDeviceName") or (exts[0].get("fullName") if exts else None),
           "os": os_, "imei": sorted(set(vals.get("IMEI") or [])) or None, "serial": g("Serial Number", "Serial"),
           "phone_numbers": vals.get("MSISDN"), "time_zone": g("Time Zone")}
    low = f"{os_ or ''} {dev.get('make') or ''}".lower()
    dev["platform"] = "ios" if ("ios" in low or "apple" in low) else "android" if "android" in low else None
    out["device"] = dev
    out["extraction"] = {"tool": "Cellebrite " + (g("DeviceInfoUnitIdentifier") or "UFED"),
                         "tool_version": g("DeviceInfoUnitVersion"),
                         "report_version": pa.get("reportVersion") or g("UFED_PA_Version"),
                         "extraction_type": ", ".join(e.get("type") or e.get("name") or "" for e in exts)
                         or pa.get("extractionType"),
                         "extraction_start": g("DeviceInfoExtractionStartDateTime"),
                         "extraction_end": g("DeviceInfoExtractionEndDateTime"), "report_name": pa.get("name")}


def _probe_clbx(path: str, out: dict):
    from .logical import clbx as C
    with zipfile.ZipFile(fs_path(path)) as zf:
        names = [i.filename for i in zf.infolist() if not i.is_dir()]
        out["members"] = len(names)
        out["encrypted"] = any(i.flag_bits & 1 for i in zf.infolist())
        out["extraction"] = {"tool": "Cellebrite", "format_version": C.read_version(zf),
                             "file_systems": C.filesystems(names)}
        ufd = next((n for n in names if n.lower().endswith(".ufd") and "/" not in n.strip("/")), None)
        if ufd:
            from .logical import ufd as U
            with zf.open(ufd) as r:
                s = U.ufd_summary(U.parse_ufd(r.read(U.MAX_DESCRIPTOR)))
            out["device"] = s.get("device") or {}
            out["extraction"].update({k: v for k, v in (s.get("extraction") or {}).items() if v})
        else:
            def rd(n):
                with zf.open(n) as r:
                    return r.read(1024 * 1024)
            _platform_from_names(names, out, rd)


def _probe_ufd(path: str, kind: str, out: dict):
    from .logical import ufd as U
    with open(fs_path(path), "rb") as f:
        raw = f.read(U.MAX_DESCRIPTOR)
    if kind == "ufd":
        s = U.ufd_summary(U.parse_ufd(raw))
        out["device"] = s.get("device") or {}
        out["extraction"] = s.get("extraction") or {}
    else:
        x = U.parse_ufdx(raw)
        d = x["device"]
        out["device"] = {"make": d.get("Vendor"), "model": d.get("Model"), "os": d.get("OS") or d.get("OSVersion"),
                         "imei": [d[k] for k in d if k.upper().startswith("IMEI") and d[k]] or None,
                         "serial": d.get("SerialNumber") or d.get("Serial"),
                         "platform": U._platform(d.get("OS"), d.get("Vendor"), d.get("Model"))}
        out["extraction"] = {"tool": "Cellebrite", "extraction_type": ", ".join(
            e.get("TransferType", "") for e in x["extractions"] if e.get("TransferType")) or None,
            "extractions": len(x["extractions"])}
    refs = referenced_files(path, kind)
    out["referenced"] = [{"ref": r["ref"], "role": r["role"], "found": r["path"] is not None,
                          "rel": r["rel"], "outside_folder": r["path"] is not None and not r["inside"]} for r in refs]
    missing = [r["ref"] for r in refs if r["path"] is None]
    if missing:
        out["warning"] = (f"{len(missing)} file(s) named by the descriptor are not beside it: "
                          + ", ".join(missing[:5]))
    for r in refs:
        if r["path"] and zipfile.is_zipfile(fs_path(r["path"])):
            try:
                with zipfile.ZipFile(fs_path(r["path"])) as zf:
                    if any(i.flag_bits & 1 for i in zf.infolist()):
                        out["encrypted"] = True
            except Exception:  # noqa: BLE001
                pass


def _probe_adb(path: str, out: dict, pws: list):
    from .logical import adb_backup as A
    with open(fs_path(path), "rb") as f:
        h = A.read_header(f)
    enc = h["encryption"].upper() == "AES-256"
    out["platform"] = "android"
    out["device"] = {"platform": "android"}
    out["extraction"] = {"tool": "Android adb backup", "extraction_type": "Logical (adb backup)",
                         "backup_version": h["version"], "compressed": h["compressed"],
                         "encryption": h["encryption"]}
    out["encrypted"] = enc
    out["password_needed"] = enc
    if enc and pws:
        out["password_ok"] = False
        for i, pw in enumerate(pws):
            try:
                A.master_key(h, pw)
            except Exception:  # noqa: BLE001 - wrong password
                continue
            out.update(password_ok=True, password_needed=False, password_index=i)
            break


def _platform_from_names(names, out: dict, read=None):
    from .logical import mobile_detect as MD
    kids = MD.pseudo_children(names, read or (lambda n: None))
    try:
        info = MD.detect(kids) if kids else None
    except Exception:  # noqa: BLE001
        info = None
    if info:
        out["device"] = {**(out.get("device") or {}),
                         **{k: v for k, v in info.items() if isinstance(v, (str, int, list))}}
        out["platform"] = info.get("platform")


def _probe_zip(path: str, out: dict, pws: list):
    with zipfile.ZipFile(fs_path(path)) as zf:
        infos = zf.infolist()
        names = [i.filename for i in infos if not i.is_dir()]
        out["members"] = len(names)
        enc = [i for i in infos if i.flag_bits & 1]
        out["encrypted"] = bool(enc)
        out["password_needed"] = bool(enc)
        if enc and pws:
            out["password_ok"] = False
            for i, pw in enumerate(pws):
                try:
                    with zf.open(enc[0], pwd=pw.encode("utf-8")) as r:
                        r.read(1)
                    out.update(password_ok=True, password_needed=False, password_index=i)
                    break
                except Exception:  # noqa: BLE001
                    continue

        def rd(n):
            with zf.open(n) as r:
                return r.read(1024 * 1024)
        if out.get("container") == "itunes_backup":
            from .logical import itunes_backup as IB
            from .logical.mobile_detect import load_plist
            roots = IB.backup_roots(names)
            if roots:
                r0 = roots[0]
                g = lambda n: (load_plist(rd(r0 + n)) if (r0 + n) in names else None)  # noqa: E731
                dev, ext = IB.device_info(g("Info.plist"), g("Manifest.plist"), g("Status.plist"))
                out["device"], out["extraction"] = dev, ext
                if ext.get("encrypted"):
                    out["encrypted"] = True
                    out["password_needed"] = not out.get("password_ok")
            return
        _platform_from_names(names, out, rd if not enc else None)


def _probe_tar(path: str, out: dict, limit_s: float = 4.0):
    """Member names of a TAR (also .tar.gz) for platform markers; stops after ``limit_s`` (count is then partial)."""
    t = time.monotonic()
    names: list[str] = []
    partial = False
    with tarfile.open(fs_path(path), mode="r:*") as tf:
        for ti in tf:
            if ti.isfile():
                names.append(ti.name)
            if time.monotonic() - t > limit_s or len(names) >= MAX_MEMBERS_COUNT:
                partial = True
                break
    out["members"] = len(names)
    out["members_partial"] = partial
    _platform_from_names(names, out)


# ================================================================================================ registration
def add_file_evidence(case, path: str, label: str | None, custodian: str | None, options: dict | None,
                      actor: str | None) -> tuple[int, int]:
    """Register one file (mobile extraction or any single file) as evidence; returns (evidence_id, job_id)."""
    path = os.path.abspath(path)
    if not os.path.isfile(fs_path(path)):
        raise FileNotFoundError(f"Evidence file not found: {path}")
    if os.path.splitext(path)[1].lower() in UNSUPPORTED_EXT:
        raise ValueError(UNSUPPORTED_MESSAGE)
    opts = dict(options or {})
    opts["kind"] = "file"
    try:
        info = probe(path, opts.get("passwords"))
    except Exception as e:  # noqa: BLE001 - never block adding a file over the probe
        info = {"path": path, "kind": "file", "warning": f"probe failed: {type(e).__name__}: {e}"}
    if (info.get("vendor") or {}).get("supported") is False:
        raise ValueError(info.get("message") or UNSUPPORTED_MESSAGE)
    kind = info.get("container")
    files = acquisition_files(path, kind)
    if info.get("mobile"):
        opts["mobile_source"] = {k: info.get(k) for k in ("container", "platform", "label") if info.get(k)}
    db = case.db
    cust_id = case.custodian_id(custodian)
    label = label or os.path.basename(path)
    cur = db.execute("INSERT INTO evidence(label, source_root, custodian_id, added_at, added_by, status, options) "
                     "VALUES (?,?,?,?,?, 'queued', ?)", (label, path, cust_id, time.time(), actor, json.dumps(opts)))
    ev_id = cur.lastrowid
    db.execute("INSERT INTO items(evidence_id, parent_id, family_id, custodian_id, vpath, name, ext, is_dir, "
               "is_container, archive_depth, category, status) VALUES (?, NULL, NULL, ?, ?, ?, '', 1, 1, 0, "
               "'Folder', 'ok')", (ev_id, cust_id, f"ev{ev_id}:/", label))
    db.execute("INSERT INTO evidence_source(evidence_id, kind, path, container, mobile, probe, files) "
               "VALUES (?, 'file', ?,?,?,?,?)",
               (ev_id, path, kind, int(bool(info.get("mobile"))), json.dumps(_probe_record(info), default=str),
                json.dumps(files)))
    case.audit("evidence.add", actor=actor, target=f"ev{ev_id}",
               detail={"kind": "file", "path": path, "label": label, "custodian": custodian,
                       "options": _masked(opts), "container": kind, "mobile": bool(info.get("mobile")),
                       "device": info.get("device") or {}, "files": [
                           {k: f.get(k) for k in ("rel", "ref", "size", "role", "missing", "outside") if k in f}
                           for f in files]})
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)",
                     (json.dumps({"evidence_id": ev_id, "actor": actor, "kind": "file"}),))
    job_id = cur.lastrowid
    try:
        from .reprocess import record_fingerprint
        record_fingerprint(db, ev_id, file_fingerprint(path, files))
    except Exception:  # noqa: BLE001 - the duplicate fingerprint is a convenience
        pass
    db.commit()
    return ev_id, job_id


def mobile_folder_of(path: str) -> str | None:
    """iTunes / Finder or Huawei / Honor backup folder (or its Manifest.plist / info.xml) -> the folder."""
    return backup_folder_of(path) or huawei_folder_of(path)


def mark_mobile_backup_folder(case, ev_id: int, folder: str, passwords: list | None = None) -> dict:
    """Flag a folder evidence as a mobile backup (probe recorded; processed as a normal folder)."""
    try:
        info = probe(folder, [str(p) for p in (passwords or []) if p])
    except Exception as e:  # noqa: BLE001
        info = {"container": "itunes_folder", "mobile": True, "warning": f"{type(e).__name__}: {e}"}
    case.db.execute("INSERT OR REPLACE INTO evidence_source(evidence_id, kind, path, container, mobile, probe, files) "
                    "VALUES (?, 'mobile_backup_folder', ?, ?, 1, ?, NULL)",
                    (ev_id, folder, info.get("container") or "itunes_folder",
                     json.dumps(_probe_record(info), default=str)))
    return info


def _probe_record(info: dict) -> dict:
    return {k: v for k, v in info.items() if k not in ("seconds", "password_index", "files", "password_ok")}


def _masked(opts: dict) -> dict:
    o = dict(opts)
    for k in ("passwords", "bitlocker_keys"):
        if o.get(k):
            o[k] = f"[{len(o[k])} supplied]"
    return o


def file_fingerprint(path: str, files: list[dict] | None = None) -> dict:
    """Duplicate-check fingerprint of a single-file evidence (names, sizes and dates of its acquisition files)."""
    from .reprocess import FolderFingerprint
    fp = FolderFingerprint()
    for f in (files if files is not None else acquisition_files(path, detect_kind(path)[0])):
        if f.get("rel") and not f.get("missing"):
            fp.add(f["rel"], f.get("size") or 0, f.get("mtime"))
    r = fp.result()
    r["kind"] = "file"
    return r


def record_hashes(db, ev_id: int) -> None:
    """Copy the MD5 / SHA-1 / SHA-256 the processing computed for each acquisition file into evidence_source
    (files a descriptor names outside its folder are hashed here)."""
    src = evidence_source(db, ev_id)
    if not src or src["kind"] != "file":
        return
    pre = f"ev{ev_id}:/"
    by = {r[0][len(pre):]: r for r in db.execute(
        "SELECT vpath, size, md5, sha1, sha256 FROM items WHERE evidence_id=? AND archive_depth=0 AND is_dir=0",
        (ev_id,))}
    files = src["files"] or []
    for f in files:
        r = by.get(f.get("rel") or "")
        if r is not None:
            f.update(size=r[1], md5=r[2], sha1=r[3], sha256=r[4])
        elif f.get("path") and f.get("outside") and os.path.isfile(fs_path(f["path"])):
            if f.get("sha256"):
                continue
            try:
                from .logical.ufd import _hash_file
                f.update(_hash_file(fs_path(f["path"]), ("md5", "sha1", "sha256")))
            except OSError:
                pass
    db.execute("UPDATE evidence_source SET files=?, hashed_at=? WHERE evidence_id=?",
               (json.dumps(files), time.time(), ev_id))


def verify_acquisition(con, ev_id: int) -> dict | None:
    """Recorded acquisition hashes vs the item table (court integrity check)."""
    src = evidence_source(con, ev_id)
    if not src or src["kind"] != "file" or not src.get("hashed_at"):
        return None
    pre = f"ev{ev_id}:/"
    bad = []
    n = 0
    for f in src["files"] or []:
        if not f.get("rel") or f.get("outside") or not f.get("sha256"):
            continue
        n += 1
        r = con.execute("SELECT sha256 FROM items WHERE vpath=?", (pre + f["rel"],)).fetchone()
        if r is None or r[0] != f["sha256"]:
            bad.append(f["rel"])
    return {"files": n, "mismatch": bad, "result": "match" if not bad else "DIFFERS"}


__all__ = ["probe", "add_file_evidence", "mark_mobile_backup_folder", "backup_folder_of", "mobile_folder_of", "acquisition_files",
           "record_hashes", "source_base", "is_file_evidence", "evidence_source", "evidence_sources",
           "file_fingerprint", "verify_acquisition", "UNSUPPORTED_EXT", "UNSUPPORTED_MESSAGE"]
