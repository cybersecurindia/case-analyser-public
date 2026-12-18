"""VBA macro source extraction ([MS-OVBA]): own decompressor + dir stream parser (no oletools / GPL deps).

Works on any OLE compound file holding a VBA project storage (vbaProject.bin of OOXML macro-enabled files,
Word 97-2003 'Macros/VBA', Excel '_VBA_PROJECT_CUR/VBA', Outlook/Visio/Publisher project storages).
Macros are never executed; source is exposed as text so it is searchable and reviewable.
"""
from __future__ import annotations

import io
import struct
from typing import Optional


def decompress(data: bytes) -> bytes:
    if not data or data[0] != 0x01:
        raise ValueError("not a compressed VBA container")
    out = bytearray()
    pos = 1
    n = len(data)
    while pos + 2 <= n:
        hdr = struct.unpack_from("<H", data, pos)[0]
        size = (hdr & 0x0FFF) + 3
        compressed = hdr & 0x8000
        chunk_end = min(n, pos + size)
        pos += 2
        start = len(out)
        if not compressed:
            out += data[pos:pos + 4096]
            pos += 4096
            continue
        while pos < chunk_end:
            flags = data[pos]
            pos += 1
            for bit in range(8):
                if pos >= chunk_end:
                    break
                if not (flags >> bit) & 1:
                    out.append(data[pos])
                    pos += 1
                else:
                    if pos + 2 > chunk_end:
                        pos = chunk_end
                        break
                    token = struct.unpack_from("<H", data, pos)[0]
                    pos += 2
                    d = len(out) - start
                    bc = max((d - 1).bit_length(), 4)
                    length_mask = 0xFFFF >> bc
                    off = (token >> (16 - bc)) + 1
                    ln = (token & length_mask) + 3
                    src = len(out) - off
                    if src < 0:
                        raise ValueError("bad copy token")
                    for k in range(ln):
                        out.append(out[src + k])
        pos = chunk_end
    return bytes(out)


def _dir_modules(d: bytes) -> tuple[list[dict], str]:
    pos, n = 0, len(d)
    mods: list[dict] = []
    cur: Optional[dict] = None
    cp = "cp1252"
    while pos + 6 <= n:
        rid, size = struct.unpack_from("<HI", d, pos)
        pos += 6
        if rid == 0x0009:          # PROJECTVERSION: size field is lying (always 6 data bytes)
            size = 6
        body = d[pos:pos + size]
        pos += size
        if rid == 0x0003 and len(body) >= 2:
            c = struct.unpack_from("<H", body, 0)[0]
            cp = "cp%d" % c if c not in (65001,) else "utf-8"
            try:
                "".encode(cp)
            except LookupError:
                cp = "cp1252"
        elif rid == 0x0019:
            cur = {"name": body.decode(cp, "replace"), "stream": None, "offset": 0, "type": "module"}
            mods.append(cur)
        elif rid == 0x0047 and cur is not None:
            cur["name"] = body.decode("utf-16-le", "replace") or cur["name"]
        elif rid == 0x001A and cur is not None:
            cur["stream"] = body.decode(cp, "replace")
        elif rid == 0x0032 and cur is not None:
            cur["stream"] = body.decode("utf-16-le", "replace") or cur["stream"]
        elif rid == 0x0031 and cur is not None and len(body) >= 4:
            cur["offset"] = struct.unpack_from("<I", body, 0)[0]
        elif rid == 0x0022 and cur is not None:
            cur["type"] = "class/document"
        elif rid == 0x0010:        # dir terminator
            break
    return mods, cp


def extract_ole(ole, max_chars: int = 2_000_000) -> list[tuple[str, str]]:
    """[(module name, source code)] for every VBA project inside an OLE file."""
    out: list[tuple[str, str]] = []
    total = 0
    for path in ole.listdir(streams=True, storages=False):
        if len(path) < 2 or path[-1].lower() != "dir" or path[-2].upper() != "VBA":
            continue
        base = path[:-1]
        try:
            d = decompress(ole.openstream(path).read())
            mods, cp = _dir_modules(d)
        except Exception:  # noqa: BLE001
            continue
        for m in mods:
            if not m.get("stream"):
                continue
            try:
                raw = ole.openstream(base + [m["stream"]]).read()
                src = decompress(raw[m["offset"]:]).decode(cp, "replace")
            except Exception:  # noqa: BLE001
                continue
            src = src.replace("\r\n", "\n").rstrip("\x00")
            out.append((m["name"], src))
            total += len(src)
            if total > max_chars:
                return out
    return out


def extract_bytes(data: bytes, max_chars: int = 2_000_000) -> list[tuple[str, str]]:
    import olefile
    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except Exception:  # noqa: BLE001
        return []
    try:
        return extract_ole(ole, max_chars)
    finally:
        ole.close()


SUSPICIOUS = ("AutoOpen", "Auto_Open", "Document_Open", "Workbook_Open", "AutoExec", "Shell", "CreateObject",
              "WScript", "PowerShell", "URLDownloadToFile", "XMLHTTP", "ADODB.Stream", "Kill ", "Environ(",
              "CallByName", "GetObject", "RegWrite", "Chr(")


def summarise(mods: list[tuple[str, str]]) -> tuple[str, dict]:
    if not mods:
        return "", {}
    text = "\n\n".join(f"--- VBA module: {n} ---\n{src}" for n, src in mods)
    kw = sorted({k.strip("( ") for k in SUSPICIOUS for _n, src in mods if k.lower() in src.lower()})
    meta = {"macros": True, "contains_macros": True, "vba_modules": [n for n, _ in mods][:200]}
    if kw:
        meta["vba_keywords"] = kw
    return text, meta
