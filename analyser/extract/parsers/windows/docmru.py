"""Document recent-file lists in NTUSER.DAT (document-artifacts; docs/validation/document-artifacts.md).

Complements regextra.py (Office File / Place MRU with the [T...] FILETIME, Trusted Documents) and the RecentDocs /
OpenSave MRUs in registry.py:
  * WordPad / Paint: Software\\Microsoft\\Windows\\CurrentVersion\\Applets\\{Wordpad,Paint}\\Recent File List - File1..N
    (File1 = most recent; only File1 gets the key last-written time).
  * Office Reading Locations (Word 2013+): Software\\Microsoft\\Office\\<ver>\\Word\\Reading Locations\\Document N -
    'File Path', 'Datetime' (LOCAL time 'YYYY-MM-DDTHH:MM', kept as *_local), 'Position' (where reading stopped).
  * Office File MRU items WITHOUT the [T...] time (Office 2007 and some 365 builds store a bare path) and the
    Office 2003/2007 Open Find 'File Name MRU' lists.
  * Adobe Acrobat / Reader (all versions): Software\\Adobe\\<product>\\<ver>\\AVGeneral\\cRecentFiles\\cN (tDIText /
    tFileName / sDI path, sDate 'D:YYYYMMDDHHMMSS[+hh'mm'|Z]') and cRecentFolders\\cN.
  * Foxit Reader / PhantomPDF / PDF Editor: Software\\Foxit Software\\<product>\\... keys named '*Recent*' / '*MRU*' -
    path values (best effort; '[T...]' Office-style times are decoded when present).
All emitted as ``document.recent`` with data.application / data.kind.
"""
from __future__ import annotations

import datetime as _dt
import re

from ._common import filetime, iso

APPLETS = "Software\\Microsoft\\Windows\\CurrentVersion\\Applets"
_T = re.compile(r"^\[F[0-9A-F]{8}\]\[T([0-9A-F]{16})\](?:\[O[0-9A-F]{8}\])?\*(.*)$", re.I)
_PATHISH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/[A-Za-z]/|https?://|file:)")


def _s(v) -> str | None:
    if isinstance(v, bytes):
        try:
            t = v.decode("utf-16-le") if len(v) > 1 and v[1:2] == b"\0" else v.decode("utf-8")
        except UnicodeDecodeError:
            t = v.decode("latin-1")
        v = t.split("\0", 1)[0]
    if isinstance(v, list):
        v = "; ".join(str(x) for x in v)
    if not isinstance(v, str):
        return None
    v = v.strip()
    return v or None


def _num(name: str) -> int:
    m = re.search(r"(\d+)$", name)
    return int(m.group(1)) if m else 10 ** 6


def _pdf_date(s: str | None):
    """'D:20240305101010+05'30'' -> (utc epoch or None, local string)."""
    if not s:
        return None, None
    m = re.match(r"^D:(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?(\d{2})?(Z|[+-]\d{2}'?\d{2}'?)?", s)
    if not m:
        return None, s
    y, mo, d, h, mi, se, tz = m.groups()
    try:
        dt = _dt.datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(se or 0))
    except ValueError:
        return None, s
    loc = dt.strftime("%Y-%m-%d %H:%M:%S")
    if tz is None:
        return None, loc
    if tz == "Z":
        return dt.replace(tzinfo=_dt.timezone.utc).timestamp(), loc
    sign = 1 if tz[0] == "+" else -1
    digits = re.sub(r"\D", "", tz)
    off = _dt.timedelta(hours=int(digits[:2]), minutes=int(digits[2:4] or 0)) * sign
    return dt.replace(tzinfo=_dt.timezone(off)).timestamp(), loc


def _recent_file_list(root, c) -> None:
    for app in ("Wordpad", "Paint"):
        base = f"{APPLETS}\\{app}\\Recent File List"
        k = root.get(base)
        if k is None:
            continue
        vals = sorted((v for v in k.values() if v.name.lower().startswith("file")), key=lambda v: _num(v.name))
        for pos, v in enumerate(vals):
            p = _s(v.value)
            if not p:
                continue
            c.add("document.recent", k.last_written if pos == 0 else None, f"{app} recent file: {p}",
                  {"application": "WordPad" if app == "Wordpad" else "Paint", "kind": f"{app.lower()}_recent",
                   "path": p, "mru_position": pos, "key_last_written": iso(k.last_written),
                   "ts_basis": "key last written (most recent entry)" if pos == 0 else None}, base, v.name)


def _office(root, c) -> None:
    office = root.get("Software\\Microsoft\\Office")
    for ver in (office.subkeys() if office else []):
        if not re.match(r"^\d+\.\d+$", ver.name):
            continue
        rl = ver.get("Word\\Reading Locations")
        for d in (rl.subkeys() if rl else []):
            fp = _s(d.val("File Path"))
            if not fp:
                continue
            when = _s(d.val("Datetime"))
            c.add("document.recent", None, f"Word reading location: {fp}" + (f" (last read {when} local)"
                                                                                if when else ""),
                  {"application": "Word", "kind": "office_reading_location", "office_version": ver.name,
                   "path": fp, "last_read_local": when, "position": _s(d.val("Position")),
                   "key_last_written": iso(d.last_written),
                   "ts_basis": "Datetime value is LOCAL time (not converted)" if when else None},
                  f"Software\\Microsoft\\Office\\{ver.name}\\Word\\Reading Locations\\{d.name}")
        for app in ver.subkeys():
            lists = [("File MRU", app.subkey("File MRU"))]
            um = app.subkey("User MRU")
            for ident in (um.subkeys() if um else []):
                lists.append(("File MRU", ident.subkey("File MRU")))
            for kind, k in lists:
                for v in (k.values() if k else []):
                    s = _s(v.value)
                    if not s or _T.match(s) or not v.name.lower().startswith("item"):
                        continue
                    p = s.split("*", 1)[-1]
                    if not _PATHISH.match(p):
                        continue
                    c.add("document.recent", None, f"Office {app.name} recent file: {p}",
                          {"application": f"Office {app.name}", "kind": "office_mru_untimed",
                           "office_version": ver.name, "path": p, "entry": v.name, "mru_position": _num(v.name) - 1},
                          f"Software\\Microsoft\\Office\\{ver.name}\\{app.name}\\{kind}", v.name)
        of = ver.get("Common\\Open Find")
        for prog in (of.subkeys() if of else []):
            for action in ("Open", "Save As", "Open As"):
                k = prog.get(f"Settings\\{action}\\File Name MRU")
                if k is None:
                    continue
                raw = k.value("Value")
                items = []
                if raw is not None:
                    v = raw.value
                    if isinstance(v, list):
                        items = v
                    elif isinstance(raw.raw, bytes):
                        items = [x for x in raw.raw.decode("utf-16-le", "replace").split("\0") if x]
                for pos, p in enumerate(items):
                    c.add("document.recent", k.last_written if pos == 0 else None,
                          f"{prog.name} {action.lower()} dialog: {p}",
                          {"application": prog.name, "kind": "office_open_find", "office_version": ver.name,
                           "dialog": action, "path": p, "mru_position": pos,
                           "ts_basis": "key last written (most recent entry)" if pos == 0 else None},
                          f"Software\\Microsoft\\Office\\{ver.name}\\Common\\Open Find\\{prog.name}\\Settings\\"
                          f"{action}\\File Name MRU", "Value")


def _adobe(root, c) -> None:
    adobe = root.get("Software\\Adobe")
    for prod in (adobe.subkeys() if adobe else []):
        for ver in prod.subkeys():
            av = ver.subkey("AVGeneral")
            if av is None:
                continue
            for lst, kind in (("cRecentFiles", "acrobat_recent_file"), ("cRecentFolders", "acrobat_recent_folder")):
                k = av.subkey(lst)
                for pos, e in enumerate(sorted(k.subkeys() if k else [], key=lambda x: _num(x.name))):
                    p = _s(e.val("tDIText")) or _s(e.val("sDI")) or _s(e.val("tFileName"))
                    if not p:
                        continue
                    if p.startswith("/") and re.match(r"^/[A-Za-z]/", p):
                        p = p[1] + ":" + p[2:].replace("/", "\\")
                    utc, loc = _pdf_date(_s(e.val("sDate")))
                    c.add("document.recent", utc or (e.last_written if pos == 0 else None),
                          f"{prod.name} recent {'folder' if 'folder' in kind else 'file'}: {p}",
                          {"application": f"{prod.name} {ver.name}", "kind": kind, "path": p,
                           "file_name": _s(e.val("tFileName")), "mru_position": pos, "date_recorded": loc,
                           "file_size": e.val("uFileSize") if isinstance(e.val("uFileSize"), int) else None,
                           "page_count": e.val("uPageCount") if isinstance(e.val("uPageCount"), int) else None,
                           "key_last_written": iso(e.last_written),
                           "ts_basis": "sDate (with zone offset, converted to UTC)" if utc else
                           ("key last written (most recent entry)" if pos == 0 else
                            ("sDate has no zone - kept as recorded" if loc else None))},
                          f"Software\\Adobe\\{prod.name}\\{ver.name}\\AVGeneral\\{lst}\\{e.name}")


def _foxit(root, c) -> None:
    fx = root.get("Software\\Foxit Software")
    if fx is None:
        return
    seen = set()

    def walk(k, path, depth):
        if depth > 5:
            return
        if re.search(r"(?i)recent|mru|history", k.name):
            vals = sorted(k.values(), key=lambda v: _num(v.name))
            for pos, v in enumerate(vals):
                s = _s(v.value)
                if not s:
                    continue
                m = _T.match(s)
                p = m.group(2) if m else s.split("*", 1)[-1]
                if not _PATHISH.match(p) or (path, p) in seen:
                    continue
                seen.add((path, p))
                ts = filetime(int(m.group(1), 16)) if m else None
                c.add("document.recent", ts or (k.last_written if pos == 0 else None), f"Foxit recent file: {p}",
                      {"application": path.split("\\")[2] if path.count("\\") >= 2 else "Foxit",
                       "kind": "foxit_recent", "path": p, "entry": v.name, "mru_position": pos,
                       "key_last_written": iso(k.last_written),
                       "ts_basis": "last opened (FILETIME in the MRU item, UTC)" if ts else
                       ("key last written (first listed entry)" if pos == 0 else None)}, path, v.name)
        for s in k.subkeys():
            walk(s, f"{path}\\{s.name}", depth + 1)
    walk(fx, "Software\\Foxit Software", 0)


def add_from_ntuser(h, c) -> None:
    root = h.root
    for fn in (_recent_file_list, _office, _adobe, _foxit):
        try:
            fn(root, c)
        except Exception as e:  # noqa: BLE001 - one list failing never loses the others
            c.meta.setdefault("extra_errors", {})[f"docmru.{fn.__name__}"] = f"{type(e).__name__}: {str(e)[:200]}"
