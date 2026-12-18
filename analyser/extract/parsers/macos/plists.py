"""macOS property-list artifacts: launchd jobs, login / background items, recent items (shared file lists).

  * LaunchAgents / LaunchDaemons (*.plist under /Library, ~/Library or /System/Library Launch{Agents,Daemons}):
    Label, Program / ProgramArguments, RunAtLoad, KeepAlive, StartInterval / StartCalendarInterval, WatchPaths,
    UserName, Disabled -> ``persistence.autostart``; non-Apple labels outside /System are flagged ``third_party``.
  * Login items: com.apple.loginitems.plist (≤ 10.12), backgrounditems.btm (10.13 - 12) and
    BackgroundItems-v*.btm (13+) - NSKeyedArchiver; each item with a name / URL / bookmark path / bundle id ->
    ``persistence.autostart``.
  * Recent items: *.sfl / *.sfl2 / *.sfl3 (com.apple.LSSharedFileList.*: RecentDocuments, RecentApplications,
    RecentServers, FavoriteItems, ApplicationRecentDocuments/<bundle>.sfl2 ...) -> ``user.recent_item`` with the
    item's path resolved from its bookmark (book / TOC / path-components) and its list position (0 = most recent
    for recent lists). No per-item time is stored except a bookmark creation date when present.
"""
from __future__ import annotations

import plistlib
import re
import struct
from typing import Optional

from ..os_common import iso, mac_abs
from . import art


# ------------------------------------------------------------------ NSKeyedArchiver
def unarchive(p) -> object:
    """Resolve an NSKeyedArchiver plist into plain Python (dict / list / str / bytes / numbers). Cycles are cut."""
    if not isinstance(p, dict) or "$objects" not in p:
        return p
    objs = p.get("$objects") or []

    def res(v, depth=0, seen=()):
        if depth > 40:
            return None
        if isinstance(v, plistlib.UID):
            i = v.data
            if i in seen or i >= len(objs):
                return None
            return res(objs[i], depth + 1, seen + (i,))
        if isinstance(v, dict):
            if "NS.keys" in v and "NS.objects" in v:
                ks = [res(k, depth + 1, seen) for k in v["NS.keys"]]
                vs = [res(o, depth + 1, seen) for o in v["NS.objects"]]
                return {str(k): x for k, x in zip(ks, vs)}
            if "NS.objects" in v:
                return [res(o, depth + 1, seen) for o in v["NS.objects"]]
            if "NS.string" in v:
                return v["NS.string"]
            if "NS.bytes" in v:
                return v["NS.bytes"]
            if "NS.data" in v:
                return res(v["NS.data"], depth + 1, seen)
            if "NS.relative" in v:
                rel = res(v["NS.relative"], depth + 1, seen)
                base = res(v.get("NS.base"), depth + 1, seen) if v.get("NS.base") is not None else None
                return {"$url": (str(base) if base else "") + str(rel or "")}
            if "NS.time" in v:
                return {"$date": mac_abs(v["NS.time"])}
            return {k: res(x, depth + 1, seen) for k, x in v.items() if k != "$class"}
        if isinstance(v, list):
            return [res(x, depth + 1, seen) for x in v]
        if v == "$null":
            return None
        return v
    top = p.get("$top") or {}
    root = top.get("root", next(iter(top.values()), None)) if isinstance(top, dict) else None
    return res(root)


def bookmark(b: bytes) -> dict:
    """Apple bookmark ('book') -> {'path', 'volume_path', 'volume_name', 'created'} (best effort)."""
    out: dict = {}
    if not isinstance(b, (bytes, bytearray)) or len(b) < 52 or b[:4] != b"book":
        return out
    try:
        dstart = struct.unpack_from("<I", b, 12)[0]
        toc = dstart + struct.unpack_from("<I", b, dstart)[0]

        def rec(off):
            o = dstart + off
            ln, typ = struct.unpack_from("<II", b, o)
            return typ, b[o + 8:o + 8 + ln]

        def val(off):
            typ, data = rec(off)
            if typ == 0x0101:
                return data.decode("utf-8", "replace")
            if typ == 0x0601:
                return [val(struct.unpack_from("<I", data, i)[0]) for i in range(0, len(data) - 3, 4)]
            if typ == 0x0400 and len(data) == 8:
                return {"$date": mac_abs(struct.unpack(">d", data)[0])}
            if typ in (0x0303, 0x0304) and len(data) >= 4:
                return struct.unpack_from("<i" if typ == 0x0303 else "<q", data)[0]
            return data
        guard = 0
        while toc and guard < 16:
            guard += 1
            _size, magic, _ident, nxt, count = struct.unpack_from("<IIIII", b, toc)
            if magic != 0xFFFFFFFE:
                break
            for i in range(count):
                key, off, _r = struct.unpack_from("<III", b, toc + 20 + 12 * i)
                if key == 0x1004:
                    comps = val(off)
                    if isinstance(comps, list):
                        out["path"] = "/" + "/".join(str(c) for c in comps if isinstance(c, str))
                elif key == 0x2002:
                    out["volume_path"] = val(off)
                elif key == 0x2010:
                    out["volume_name"] = val(off)
                elif key == 0x1040:
                    v = val(off)
                    if isinstance(v, dict):
                        out["created"] = v.get("$date")
            toc = dstart + nxt if nxt else 0
    except (struct.error, IndexError, RecursionError):
        pass
    return out


def _load(raw: bytes):
    try:
        return plistlib.loads(raw)
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ launchd
def launchd_kind(path: Optional[str]) -> Optional[str]:
    p = (path or "").replace("\\", "/").lower()
    m = re.search(r"/(launchagents|launchdaemons)/[^/]+\.plist$", p)
    if not m:
        return None
    return ("agent" if m.group(1) == "launchagents" else "daemon")


def launchd(raw: bytes, name: str, path: Optional[str]) -> Optional[dict]:
    p = _load(raw)
    if not isinstance(p, dict) or not ("Label" in p or "Program" in p or "ProgramArguments" in p):
        return None
    lp = (path or "").replace("\\", "/")
    kind = launchd_kind(path) or "job"
    scope = "Apple (System)" if lp.lower().startswith(("/system/", "system/")) else \
        ("user" if re.search(r"/Users/[^/]+/Library/", lp, re.I) else "all users / system")
    prog = p.get("Program")
    args = p.get("ProgramArguments") if isinstance(p.get("ProgramArguments"), list) else None
    cmd = " ".join(str(x) for x in ([prog] if prog and not args else []) + (args or []))
    label = str(p.get("Label") or name)
    third = not label.startswith("com.apple.") and scope != "Apple (System)"
    d = {"mechanism": f"launchd {kind}", "label": label, "program": prog, "arguments": [str(x) for x in args or []],
         "command": cmd or None, "run_at_load": p.get("RunAtLoad"), "keep_alive": str(p.get("KeepAlive"))
         if p.get("KeepAlive") is not None else None, "start_interval": p.get("StartInterval"),
         "start_calendar_interval": str(p.get("StartCalendarInterval")) if p.get("StartCalendarInterval") else None,
         "watch_paths": p.get("WatchPaths"), "user_name": p.get("UserName"), "disabled": p.get("Disabled"),
         "scope": scope, "third_party": third or None, "file": path or name,
         "note": "no time in the plist; the file's modification / creation time shows when it was installed"}
    title = f"launchd {kind} {label}: {cmd[:200] or '-'}" + (" [third-party]" if third else "")
    return {"artifacts": [art("persistence.autostart", None, title, d, f"launchd:{path or name}", "launchd")],
            "meta": {"os_artifact": f"launchd_{kind}"}}


# ------------------------------------------------------------------ login / background items
def _items_with(obj, keys: set, out: list, depth=0):
    if depth > 30 or len(out) > 5000:
        return
    if isinstance(obj, dict):
        if keys & set(obj):
            out.append(obj)
        for v in obj.values():
            _items_with(v, keys, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _items_with(v, keys, out, depth + 1)


def _url(v) -> Optional[str]:
    if isinstance(v, dict) and "$url" in v:
        return v["$url"]
    return v if isinstance(v, str) else None


def login_items(raw: bytes, name: str, path: Optional[str]) -> Optional[dict]:
    p = _load(raw)
    if p is None:
        return None
    root = unarchive(p)
    found: list = []
    _items_with(root, {"name", "Name", "url", "URL", "executablePath", "bundleIdentifier", "Alias", "bookmark",
                       "Bookmark"}, found)
    arts, seen = [], set()
    for it in found:
        bm = it.get("bookmark") or it.get("Bookmark") or it.get("Alias") or it.get("data")
        bmi = bookmark(bm if isinstance(bm, (bytes, bytearray)) else (bm.get("data") if isinstance(bm, dict) else b""))
        nm = it.get("name") or it.get("Name")
        url = _url(it.get("url") or it.get("URL"))
        exe = it.get("executablePath")
        target = bmi.get("path") or url or exe
        if not (nm or target):
            continue
        key = (str(nm), str(target))
        if key in seen:
            continue
        seen.add(key)
        d = {"mechanism": "login item", "name": nm if isinstance(nm, str) else None, "target": target,
             "bundle_id": it.get("bundleIdentifier"), "developer": it.get("developerName"),
             "type": it.get("type"), "disposition": it.get("disposition"), "file": path or name}
        arts.append(art("persistence.autostart", None, f"Login / background item: {nm or target}"
                        + (f" → {target}" if target and nm else ""), d, f"loginitem:{path or name}:{len(arts)}",
                        "login_items"))
    if not arts:
        return None
    return {"artifacts": arts, "meta": {"os_artifact": "login_items", "items": len(arts),
                                        "support_note": "macOS login / background items (NSKeyedArchiver; best "
                                                        "effort item extraction)."}}


# ------------------------------------------------------------------ recent items (sfl / sfl2 / sfl3)
def is_sfl(name: str) -> bool:
    return name.lower().endswith((".sfl", ".sfl2", ".sfl3"))


def sfl(raw: bytes, name: str, path: Optional[str]) -> Optional[dict]:
    p = _load(raw)
    if p is None:
        return None
    root = unarchive(p)
    items = root.get("items") if isinstance(root, dict) else None
    if items is None:
        found: list = []
        _items_with(root, {"Bookmark", "bookmark", "URL"}, found)
        items = found
    lst = re.sub(r"\.sfl[23]?$", "", name, flags=re.I).replace("com.apple.LSSharedFileList.", "")
    arts = []
    for pos, it in enumerate(items or []):
        if not isinstance(it, dict):
            continue
        bm = it.get("Bookmark") or it.get("bookmark")
        bmi = bookmark(bm) if isinstance(bm, (bytes, bytearray)) else {}
        url = _url(it.get("URL"))
        nm = it.get("Name") or it.get("name")
        target = bmi.get("path") or url or nm
        if not target:
            continue
        d = {"list": lst, "position": pos, "path": bmi.get("path"), "url": url, "name": nm,
             "volume_name": bmi.get("volume_name"), "volume_path": bmi.get("volume_path"),
             "bookmark_created": iso(bmi.get("created")), "file": path or name,
             "uuid": it.get("uuid") if isinstance(it.get("uuid"), str) else None,
             "ts_basis": "none stored - list order (position 0 = most recent for recent lists)"}
        arts.append(art("user.recent_item", None, f"Recent item ({lst}) #{pos}: {target}", d,
                        f"sfl:{path or name}:{pos}", "sfl"))
    return {"artifacts": arts, "meta": {"os_artifact": "shared_file_list", "list": lst, "items": len(arts)}}
