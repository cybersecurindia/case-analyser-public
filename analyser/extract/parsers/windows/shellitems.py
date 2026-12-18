"""Shell item (ITEMIDLIST) parsing for ShellBags, LNK target ID lists and Open/Save MRUs.

Supported: root folders (known-folder GUIDs), volumes / drive letters, file entries (with the 0xBEEF0004 extension
block: long name, created / accessed times, MFT reference), network locations, URIs, control-panel items, and the
Vista+ "users property view" items that carry a file entry. Anything else is labelled with its class byte so a path
is never silently shortened. Times inside file-entry items are FAT local times (2 s resolution) and reported as such;
extension-block times are the same kind (local, FAT); NOT converted to UTC.
"""
from __future__ import annotations

import struct
from typing import Optional

from ._common import dos_datetime, guid, naive_iso

KNOWN_FOLDERS = {
    "{20D04FE0-3AEA-1069-A2D8-08002B30309D}": "My Computer",
    "{450D8FBA-AD25-11D0-98A8-0800361B1103}": "My Documents",
    "{208D2C60-3AEA-1069-A2D7-08002B30309D}": "My Network Places",
    "{F02C1A0D-BE21-4350-88B0-7367FC96EF3C}": "Network",
    "{645FF040-5081-101B-9F08-00AA002F954E}": "Recycle Bin",
    "{21EC2020-3AEA-1069-A2DD-08002B30309D}": "Control Panel",
    "{26EE0668-A00A-44D7-9371-BEB064C98683}": "Control Panel",
    "{59031A47-3F72-44A7-89C5-5595FE6B30EE}": "Users",
    "{031E4825-7B94-4DC3-B131-E946B44C8DD5}": "Libraries",
    "{22877A6D-37A1-461A-91B0-DBDA5AAEBC99}": "Recent Places",
    "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}": "Desktop",
    "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}": "Documents",
    "{374DE290-123F-4565-9164-39C4925E467B}": "Downloads",
    "{4BD8D571-6D19-48D3-BE97-422220080E43}": "Music",
    "{33E28130-4E1E-4676-835A-98395C3BC3BB}": "Pictures",
    "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}": "Videos",
    "{1CF1260C-4DD0-4EBB-811F-33C572699FDE}": "Music",
    "{3ADD1653-EB32-4CB0-BBD7-DFA0ABB5ACCA}": "Pictures",
    "{A0953C92-50DC-43BF-BE83-3742FED03C9C}": "Videos",
    "{A8CDFF1C-4878-43BE-B5FD-F8091C1C60D0}": "Documents",
    "{088E3905-0323-4B02-9826-5D99428E115F}": "Downloads",
    "{24AD3AD4-A569-4530-98E1-AB02F9417AA8}": "Pictures",
    "{D3162B92-9365-467A-956B-92703ACA08AF}": "Documents",
    "{F86FA3AB-70D2-4FC7-9C99-FCBF05467F3A}": "Videos",
    "{3DFDF296-DBEC-4FB4-81D1-6A3438BCF4DE}": "Music",
    "{0DB7E03F-FC29-4DC6-9020-FF41B59E513A}": "3D Objects",
    "{018D5C66-4533-4307-9B53-224DE2ED1FE6}": "OneDrive",
    "{5E6C858F-0E22-4760-9AFE-EA3317B67173}": "User profile",
    "{9343812E-1C37-4A49-A12E-4B2D810D956B}": "Search results",
    "{679F85CB-0220-4080-B29B-5540CC05AAB6}": "Quick access",
    "{F874310E-B6B7-47DC-BC84-B9E6B38F5903}": "Home",
    "{1F4DE370-D627-11D1-BA4F-00A0C91EEDBA}": "Network computers",
    "{2227A280-3AEA-1069-A2DE-08002B30309D}": "Printers",
    "{7007ACC7-3202-11D1-AAD2-00805FC1270E}": "Network connections",
    "{ED228FDF-9EA8-4870-83B1-96B02CFE0D52}": "Games",
    "{B155BDF8-02F0-451E-9A26-AE317CFD7779}": "Delegate folder",
    "{E88865EA-0E1C-4E20-9AA6-EDCD0212C87C}": "Gallery",
}
KNOWN_FOLDER_PATHS = {   # UserAssist / LNK paths beginning with a known-folder GUID
    "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}": "C:\\Windows\\System32",
    "{6D809377-6AF0-444B-8957-A3773F02200E}": "C:\\Program Files",
    "{7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E}": "C:\\Program Files (x86)",
    "{F38BF404-1D43-42F2-9305-67DE0B28FC23}": "C:\\Windows",
    "{D65231B0-B2F1-4857-A4CE-A8E7C6EA7D27}": "C:\\Windows\\SysWOW64",
    "{0139D44E-6AFE-49F2-8690-3DAFCAE6FFB8}": "%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs",
    "{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}": "%AppData%\\Microsoft\\Windows\\Start Menu\\Programs",
    "{9E3995AB-1F9C-4F13-B827-48B24B6C7174}": "%AppData%\\Microsoft\\Internet Explorer\\Quick Launch\\User Pinned",
    "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}": "%UserProfile%\\Desktop",
    "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}": "%UserProfile%\\Documents",
    "{374DE290-123F-4565-9164-39C4925E467B}": "%UserProfile%\\Downloads",
    "{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}": "%LocalAppData%",
    "{3EB685DB-65F9-4CF6-A03A-E3EF65729F3D}": "%AppData%",
    "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}": "%ProgramData%",
    "{5E6C858F-0E22-4760-9AFE-EA3317B67173}": "%UserProfile%",
}


def expand_known(path: str) -> str:
    if path.startswith("{") and "}" in path:
        g = path[:path.index("}") + 1].upper()
        if g in KNOWN_FOLDER_PATHS:
            return KNOWN_FOLDER_PATHS[g] + path[len(g):]
    return path


def split_list(b: bytes, off: int = 0, max_items: int = 64) -> list[bytes]:
    """ITEMIDLIST -> list of item byte strings (each without its 2-byte size)."""
    out = []
    while off + 2 <= len(b) and len(out) < max_items:
        n = struct.unpack_from("<H", b, off)[0]
        if n == 0:
            break
        if n < 3 or off + n > len(b):
            break
        out.append(bytes(b[off + 2:off + n]))
        off += n
    return out


def _str_at(b: bytes, off: int, unicode: bool) -> str:
    if unicode:
        i = off
        while i + 1 < len(b) and (b[i] or b[i + 1]):
            i += 2
        return b[off:i].decode("utf-16-le", "replace")
    i = b.find(b"\0", off)
    return b[off:(i if i >= 0 else len(b))].decode("cp1252", "replace")


def _beef0004(b: bytes) -> dict:
    """Extension block 0xBEEF0004 at the end of a file-entry item (Windows XP+)."""
    out = {}
    if len(b) < 10:
        return out
    # the offset of the extension block is stored in the last 2 bytes of the item
    eo = struct.unpack_from("<H", b, len(b) - 2)[0] - 2
    if eo < 0 or eo + 26 > len(b):
        i = b.find(b"\x04\x00\xef\xbe")
        if i < 4:
            return out
        eo = i - 4
    size, ver, sig = struct.unpack_from("<HHI", b, eo)
    if sig != 0xBEEF0004:
        return out
    cd, ct, ad, at = struct.unpack_from("<HHHH", b, eo + 8)
    out["created_local"] = naive_iso(dos_datetime(cd, ct))
    out["accessed_local"] = naive_iso(dos_datetime(ad, at))
    p = eo + 18
    if ver >= 7 and p + 8 <= len(b):
        p += 2
        ref = struct.unpack_from("<Q", b, p)[0]
        out["mft_entry"] = ref & 0xFFFFFFFFFFFF
        out["mft_sequence"] = ref >> 48
        p += 8 + 8
    if ver >= 3:
        p += 2   # long string size
    if ver >= 9:
        p += 4
    if ver >= 8:
        p += 4
    name = _str_at(b, p, True) if p < len(b) else ""
    if name:
        out["long_name"] = name
    return out


def parse_item(b: bytes) -> dict:
    """One shell item (bytes after the size field) -> {kind, name, ...}."""
    if not b:
        return {"kind": "empty", "name": ""}
    t = b[0]
    try:
        if t == 0x1F and len(b) >= 18:
            g = guid(b, 2)
            return {"kind": "root", "name": KNOWN_FOLDERS.get(g, g), "guid": g}
        if 0x20 <= t <= 0x2F:
            name = _str_at(b, 1, False)
            if len(name) >= 2 and name[1] == ":":
                return {"kind": "volume", "name": name.rstrip("\\")}
            if len(b) >= 18 and t in (0x2E, 0x2F):
                g = guid(b, 2)
                return {"kind": "volume", "name": KNOWN_FOLDERS.get(g, g), "guid": g}
            return {"kind": "volume", "name": name.rstrip("\\") or "Volume"}
        if 0x30 <= t <= 0x3F and len(b) >= 12:
            size, md, mt, attrs = struct.unpack_from("<IHHH", b, 2)
            unicode = bool(t & 0x04)
            short = _str_at(b, 12, unicode)
            out = {"kind": "folder" if t & 0x01 else "file", "name": short, "short_name": short,
                   "modified_local": naive_iso(dos_datetime(md, mt))}
            if not unicode:
                out.update({k: v for k, v in _beef0004(b).items() if v})
                if out.get("long_name"):
                    out["name"] = out["long_name"]
            if not (t & 0x01):
                out["size"] = size
            return out
        if 0x40 <= t <= 0x4F:
            name = _str_at(b, 4, False) if len(b) > 4 else ""
            return {"kind": "network", "name": name}
        if t == 0x61:
            # URI item: flags u8, data size u16 ... string
            uni = bool(b[1] & 0x80) if len(b) > 1 else False
            ds = struct.unpack_from("<H", b, 2)[0] if len(b) >= 4 else 0
            s = _str_at(b, 4 + ds, uni) if ds else ""
            if not s:
                i = b.find(b"\x00h\x00t\x00t\x00p")
                s = _str_at(b, i - 1, True) if i > 0 else _str_at(b, 8, False)
            return {"kind": "uri", "name": s}
        if t == 0x71 and len(b) >= 30:
            g = guid(b, 12)
            return {"kind": "control_panel", "name": KNOWN_FOLDERS.get(g, g), "guid": g}
        if t in (0x00, 0x74, 0x01):
            # Users property view / delegate: may embed a file entry ("CFSF") after a GUID
            i = b.find(b"CFSF")
            if i >= 0 and i + 6 < len(b):
                inner_size = struct.unpack_from("<H", b, i + 4)[0]
                inner = b[i + 6:i + 4 + inner_size] if inner_size else b[i + 6:]
                if inner:
                    it = parse_item(b"\x31" + inner[1:] if inner[0] not in range(0x30, 0x40) else inner)
                    if it.get("name"):
                        rest = _beef0004(b)
                        it.update({k: v for k, v in rest.items() if v})
                        if rest.get("long_name"):
                            it["name"] = rest["long_name"]
                        return it
            return {"kind": "property_view", "name": "<property view 0x%02X>" % t}
    except (struct.error, IndexError):
        pass
    return {"kind": "unknown", "name": "<shell item 0x%02X>" % t}


def join_path(parts: list[str]) -> str:
    out = ""
    for p in parts:
        if not p:
            continue
        if not out:
            out = p
        elif out.endswith("\\") or out.endswith("/"):
            out += p
        elif p.startswith("\\\\") or "://" in p:
            out = p
        elif out in ("My Computer", "Desktop", "Home", "Quick access") and (len(p) >= 2 and p[1] == ":"):
            out = p
        else:
            out += "\\" + p
    return out


def list_path(b: bytes, off: int = 0) -> tuple[str, list[dict]]:
    items = [parse_item(x) for x in split_list(b, off)]
    return join_path([i.get("name", "") for i in items]), items
