"""Windows Shell Link (.lnk) parser (MS-SHLLINK) and Jump Lists (AutomaticDestinations / CustomDestinations).

LNK: header times (target created / modified / accessed, UTC), size, attributes, target ID list path, LinkInfo
(local base path, network share, drive type, volume serial, volume label), string data (name, relative path,
working dir, arguments, icon), extra data (environment path, known folder, tracker: NetBIOS machine id + droid
GUIDs -> MAC address). Jump lists: AutomaticDestinations are OLE files of LNK streams + a DestList stream (entry
number, last access time, pin state, access count, hostname); CustomDestinations are concatenated LNK records.
"""
from __future__ import annotations

import io
import re
import struct
from typing import Optional

from ._common import Capped, art, asciiz, filetime, guid, iso, uuid1_info
from .shellitems import list_path

LNK_HEADER = b"L\x00\x00\x00\x01\x14\x02\x00\x00\x00\x00\x00\xc0\x00\x00\x00\x00\x00\x00\x46"
DRIVE_TYPES = {0: "unknown", 1: "no root dir", 2: "removable", 3: "fixed", 4: "network", 5: "CD-ROM", 6: "RAM disk"}
ATTRS = {0x1: "read-only", 0x2: "hidden", 0x4: "system", 0x10: "directory", 0x20: "archive", 0x80: "normal",
         0x100: "temporary", 0x800: "compressed", 0x4000: "encrypted"}


class LnkError(ValueError):
    pass


def parse_lnk(b: bytes) -> dict:
    if len(b) < 76 or b[:20] != LNK_HEADER:
        raise LnkError("not a shell link")
    flags, attrs = struct.unpack_from("<II", b, 20)
    d = {"target_created": iso(filetime(b[28:36])), "target_accessed": iso(filetime(b[36:44])),
         "target_modified": iso(filetime(b[44:52])), "target_size": struct.unpack_from("<I", b, 52)[0],
         "target_attributes": [v for k, v in ATTRS.items() if attrs & k]}
    off = 76
    unicode = bool(flags & 0x80)
    if flags & 0x01 and off + 2 <= len(b):
        n = struct.unpack_from("<H", b, off)[0]
        path, _items = list_path(b[off + 2:off + 2 + n])
        if path:
            d["idlist_path"] = path
        off += 2 + n
    if flags & 0x02 and off + 28 <= len(b):
        li = b[off:off + struct.unpack_from("<I", b, off)[0]]
        _parse_linkinfo(li, d)
        off += max(4, len(li))
    for bit, key in ((0x04, "name"), (0x08, "relative_path"), (0x10, "working_dir"), (0x20, "arguments"),
                     (0x40, "icon_location")):
        if flags & bit and off + 2 <= len(b):
            n = struct.unpack_from("<H", b, off)[0]
            if unicode:
                s = b[off + 2:off + 2 + 2 * n].decode("utf-16-le", "replace")
                off += 2 + 2 * n
            else:
                s = b[off + 2:off + 2 + n].decode("cp1252", "replace")
                off += 2 + n
            if s:
                d[key] = s
    # extra data blocks
    guard = 0
    while off + 8 <= len(b) and guard < 32:
        guard += 1
        size, sig = struct.unpack_from("<II", b, off)
        if size < 8 or off + size > len(b):
            break
        blk = b[off:off + size]
        if sig == 0xA0000003 and size >= 0x60:
            d["machine_id"] = asciiz(blk, 16, 16) or None
            d["droid_volume"] = guid(blk, 32)
            d["droid_file"] = guid(blk, 48)
            d["birth_droid_volume"] = guid(blk, 64)
            d["birth_droid_file"] = guid(blk, 80)
            u = uuid1_info(d["droid_file"]) or uuid1_info(d["birth_droid_file"])
            if u.get("mac"):
                d["mac_address"] = u["mac"]
            if u.get("time"):
                d["droid_time"] = iso(u["time"])
        elif sig == 0xA0000001 and size >= 0x314:
            s = blk[0x108:0x108 + 520].decode("utf-16-le", "replace").split("\0")[0] or asciiz(blk, 8, 260)
            if s:
                d["environment_path"] = s
        elif sig == 0xA000000B and size >= 0x1C:
            d["known_folder"] = guid(blk, 8)
        off += size
    d["target_path"] = (d.get("local_path") or d.get("network_path") or d.get("environment_path") or
                        d.get("idlist_path") or d.get("relative_path"))
    return {k: v for k, v in d.items() if v not in (None, "", [])}


def _parse_linkinfo(li: bytes, d: dict) -> None:
    if len(li) < 28:
        return
    size, hsize, lflags, vol_off, base_off, net_off, suffix_off = struct.unpack_from("<7I", li, 0)
    ubase = usuffix = 0
    if hsize >= 0x24 and len(li) >= 36:
        ubase, usuffix = struct.unpack_from("<II", li, 28)
    if lflags & 1 and vol_off and vol_off + 16 <= len(li):
        vsize, dtype, serial, lab_off = struct.unpack_from("<4I", li, vol_off)
        d["drive_type"] = DRIVE_TYPES.get(dtype, str(dtype))
        d["volume_serial"] = "%04X-%04X" % (serial >> 16, serial & 0xFFFF)
        if lab_off == 0x14 and vol_off + 20 <= len(li):
            uoff = struct.unpack_from("<I", li, vol_off + 16)[0]
            lab = li[vol_off + uoff:].decode("utf-16-le", "replace").split("\0")[0]
        else:
            lab = asciiz(li, vol_off + lab_off)
        if lab:
            d["volume_label"] = lab
        base = ""
        if ubase:
            base = li[ubase:].decode("utf-16-le", "replace").split("\0")[0]
        elif base_off:
            base = asciiz(li, base_off)
        suffix = ""
        if usuffix:
            suffix = li[usuffix:].decode("utf-16-le", "replace").split("\0")[0]
        elif suffix_off:
            suffix = asciiz(li, suffix_off)
        if base:
            d["local_path"] = base + suffix
    if lflags & 2 and net_off and net_off + 20 <= len(li):
        nsize, nflags, name_off, dev_off, ptype = struct.unpack_from("<5I", li, net_off)
        share = asciiz(li, net_off + name_off) if name_off else ""
        if name_off > 0x14 and net_off + 28 <= len(li):
            uoff = struct.unpack_from("<I", li, net_off + 20)[0]
            if uoff:
                share = li[net_off + uoff:].decode("utf-16-le", "replace").split("\0")[0] or share
        dev = asciiz(li, net_off + dev_off) if nflags & 1 and dev_off else ""
        suffix = asciiz(li, suffix_off) if suffix_off else ""
        if share:
            d["network_share"] = share
            d["network_path"] = share + ("\\" + suffix if suffix else "")
        if dev:
            d["mapped_drive"] = dev


def _title(prefix: str, d: dict) -> str:
    t = d.get("target_path") or d.get("name") or "(no target path)"
    return f"{prefix}: {t}" + (f" {d['arguments'][:80]}" if d.get("arguments") else "")


def _ts(d: dict) -> Optional[float]:
    import datetime as _dt
    for k in ("target_accessed", "target_modified", "target_created"):
        if d.get(k):
            return _dt.datetime.strptime(d[k], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_dt.timezone.utc).timestamp()
    return None


def lnk_result(b: bytes, name: str, limit: int) -> dict:
    d = parse_lnk(b)
    d["lnk_name"] = name
    d["ts_basis"] = "target accessed time recorded in the shortcut"
    a = art("win.lnk", _ts(d), _title("Shortcut", d), d, "lnk:" + name, "lnk")
    lines = [f"{k}: {v}" for k, v in d.items()]
    ents = []
    return {"artifacts": [a], "text": "Windows shortcut (LNK)\n" + "\n".join(lines),
            "meta": {"windows_artifact": "lnk", "lnk": {k: v for k, v in d.items() if not isinstance(v, list)}},
            "entities": ents}


# ======================================================================= Jump Lists
APPIDS = {   # well-known AppIDs (community lists); a label only — the AppID itself is always recorded
    "1b4dd67f29cb1962": "Windows Explorer", "f01b4d95cf55d32a": "Windows Explorer",
    "5d696d521de238c3": "Google Chrome", "28c8b86deab549a1": "Internet Explorer",
    "9b9cdc69c1c24e2b": "Notepad (64-bit)", "a7bd71699cd38d1c": "Microsoft Word 2010",
    "9839aec31243a928": "Microsoft Excel 2010", "12dc1ea8e34b5a6": "Microsoft Paint",
    "9fda41b86ddcf1db": "VLC media player", "1bc392b8e104a00e": "Remote Desktop Connection",
    "de48a32edcbe79e4": "Adobe Acrobat Reader",
}


def _appid(name: str) -> tuple[Optional[str], Optional[str]]:
    m = re.match(r"([0-9a-f]{16})\.", (name or "").lower())
    if not m:
        return None, None
    return m.group(1), APPIDS.get(m.group(1))


def _destlist(b: bytes) -> dict:
    """DestList stream -> {entry_number: {...}}."""
    out = {}
    if len(b) < 32:
        return out
    ver, count = struct.unpack_from("<II", b, 0)
    off = 32
    for _ in range(min(count, 10000)):
        if ver >= 3:
            if off + 130 > len(b):
                break
            n = struct.unpack_from("<H", b, off + 128)[0]
            path = b[off + 130:off + 130 + 2 * n].decode("utf-16-le", "replace")
            e = {"entry": struct.unpack_from("<I", b, off + 88)[0],
                 "last_access": filetime(b[off + 100:off + 108]),
                 "pinned": struct.unpack_from("<i", b, off + 108)[0] != -1,
                 "access_count": struct.unpack_from("<I", b, off + 116)[0]}
            rec = 130 + 2 * n + 4
        else:
            if off + 114 > len(b):
                break
            n = struct.unpack_from("<H", b, off + 112)[0]
            path = b[off + 114:off + 114 + 2 * n].decode("utf-16-le", "replace")
            e = {"entry": struct.unpack_from("<Q", b, off + 88)[0],
                 "last_access": filetime(b[off + 100:off + 108]),
                 "pinned": struct.unpack_from("<i", b, off + 108)[0] != -1,
                 "access_count": int(struct.unpack_from("<f", b, off + 96)[0])}
            rec = 114 + 2 * n
        e["hostname"] = asciiz(b, off + 72, 16) or None
        e["droid_volume"] = guid(b, off + 8)
        e["droid_file"] = guid(b, off + 24)
        e["path"] = path
        u = uuid1_info(e["droid_file"])
        if u.get("mac"):
            e["mac_address"] = u["mac"]
        out[e["entry"]] = e
        off += rec
    return out


def automatic(opener, name: str, limit: int) -> dict:
    import olefile
    appid, app = _appid(name)
    arts = Capped(limit)
    lines = [f"Jump List (AutomaticDestinations) {name}" + (f" — {app}" if app else "")]
    with opener() as f:
        data = f.read(256 * 1024 * 1024)
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        dl = _destlist(ole.openstream("DestList").read()) if ole.exists("DestList") else {}
        for entry in ole.listdir():
            sname = entry[0]
            if sname == "DestList":
                continue
            try:
                num = int(sname, 16)
            except ValueError:
                continue
            b = ole.openstream(entry).read()
            try:
                d = parse_lnk(b)
            except LnkError:
                continue
            e = dl.get(num, {})
            d.update({"entry": num, "app_id": appid, "application": app, "jumplist": name,
                      "last_access": iso(e.get("last_access")), "pinned": e.get("pinned"),
                      "access_count": e.get("access_count"), "hostname": e.get("hostname"),
                      "destlist_path": e.get("path")})
            if e.get("mac_address") and not d.get("mac_address"):
                d["mac_address"] = e["mac_address"]
            if not d.get("target_path") and e.get("path"):
                d["target_path"] = e["path"]
            d["ts_basis"] = "DestList last access" if e.get("last_access") else "target accessed (LNK)"
            ts = e.get("last_access") or _ts(d)
            arts.add(art("win.jumplist", ts, _title("Jump List" + (f" ({app})" if app else ""), d),
                         {k: v for k, v in d.items() if v not in (None, "", [])}, f"jumplist:{name}:{sname}", "jumplist"))
            lines.append(f"{iso(ts) or ''}  {d.get('target_path') or ''} {d.get('arguments') or ''}")
    finally:
        ole.close()
    return {"artifacts": arts.items, "text": "\n".join(lines),
            "meta": {"windows_artifact": "jumplist", "jumplist_kind": "automatic", "app_id": appid,
                     "application": app, "entries": len(arts.items)}}


def custom(opener, name: str, limit: int) -> dict:
    appid, app = _appid(name)
    with opener() as f:
        data = f.read(64 * 1024 * 1024)
    arts = Capped(limit)
    lines = [f"Jump List (CustomDestinations) {name}" + (f" — {app}" if app else "")]
    pos = data.find(LNK_HEADER)
    idx = 0
    while pos >= 0:
        nxt = data.find(LNK_HEADER, pos + 20)
        chunk = data[pos:nxt if nxt > 0 else len(data)]
        try:
            d = parse_lnk(chunk)
        except (LnkError, struct.error):
            d = None
        if d:
            d.update({"entry": idx, "app_id": appid, "application": app, "jumplist": name,
                      "ts_basis": "target accessed time recorded in the shortcut"})
            ts = _ts(d)
            arts.add(art("win.jumplist", ts, _title("Jump List" + (f" ({app})" if app else ""), d), d,
                         f"jumplist:{name}:#{idx}", "jumplist"))
            lines.append(f"{iso(ts) or ''}  {d.get('target_path') or ''} {d.get('arguments') or ''}")
            idx += 1
        pos = nxt
    return {"artifacts": arts.items, "text": "\n".join(lines),
            "meta": {"windows_artifact": "jumplist", "jumplist_kind": "custom", "app_id": appid,
                     "application": app, "entries": len(arts.items)}}
