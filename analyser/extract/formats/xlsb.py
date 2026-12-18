"""Excel binary workbook (.xlsb, BIFF12 / [MS-XLSB]): own record reader (no third-party dependency).

workbook.bin (BrtBundleSh sheet names -> relationship ids), sharedStrings.bin (BrtSSTItem), worksheets
(BrtRowHdr + cell records: blank/RK/error/bool/real/inline string/shared string and the formula variants whose
cached value is used). Formula token decoding is not implemented (cached results are shown).
"""
from __future__ import annotations

import io
import posixpath
import re
import struct
import zipfile

from .common import result


def records(b: bytes):
    p, n = 0, len(b)
    while p < n:
        t = b[p]
        p += 1
        if t & 0x80:
            if p >= n:
                return
            t = (t & 0x7F) | ((b[p] & 0x7F) << 7)
            p += 1
        size, shift = 0, 0
        for _ in range(4):
            if p >= n:
                return
            c = b[p]
            p += 1
            size |= (c & 0x7F) << shift
            shift += 7
            if not c & 0x80:
                break
        yield t, b[p:p + size]
        p += size


def _wstr(b: bytes, o: int) -> tuple[str, int]:
    n = struct.unpack_from("<I", b, o)[0]
    if n == 0xFFFFFFFF:
        return "", o + 4
    s = b[o + 4:o + 4 + 2 * n].decode("utf-16-le", "replace")
    return s, o + 4 + 2 * n


def _rk(v: int) -> float:
    if v & 2:
        x = float(v >> 2) if not v & 0x80000000 else float((v >> 2) - (1 << 30))
    else:
        x = struct.unpack("<d", struct.pack("<Q", (v & 0xFFFFFFFC) << 32))[0]
    return x / 100 if v & 1 else x


ERR = {0x00: "#NULL!", 0x07: "#DIV/0!", 0x0F: "#VALUE!", 0x17: "#REF!", 0x1D: "#NAME?", 0x24: "#NUM!", 0x2A: "#N/A"}


def _num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() and abs(x) < 1e15 else repr(x)


class Xlsb:
    def __init__(self, data: bytes):
        self.z = zipfile.ZipFile(io.BytesIO(data))
        names = set(self.z.namelist())
        rels = {}
        if "xl/_rels/workbook.bin.rels" in names:
            x = self.z.read("xl/_rels/workbook.bin.rels").decode("utf-8", "replace")
            for m in re.finditer(r'<Relationship\b[^>]*>', x):
                tag = m.group(0)
                i = re.search(r'Id="([^"]+)"', tag)
                t = re.search(r'Target="([^"]+)"', tag)
                if i and t:
                    rels[i.group(1)] = posixpath.normpath(posixpath.join("xl", t.group(1))).lstrip("/")
        self.sheets: list[tuple[str, str, str]] = []   # (name, part, state)
        for t, b in records(self.z.read("xl/workbook.bin")):
            if t == 156 and len(b) >= 12:                  # BrtBundleSh
                hs = struct.unpack_from("<I", b, 0)[0] & 3
                rid, o = "", 8
                for off in (8, 12, 4):
                    try:
                        rid, o = _wstr(b, off)
                    except struct.error:
                        continue
                    if rid.startswith("rId") or rid in rels:
                        break
                name, _o = _wstr(b, o)
                part = rels.get(rid)
                if part and part in names:
                    self.sheets.append((name, part, {0: "visible", 1: "hidden", 2: "veryHidden"}.get(hs, "visible")))
        self.sst: list[str] = []
        if "xl/sharedStrings.bin" in names:
            for t, b in records(self.z.read("xl/sharedStrings.bin")):
                if t == 19 and len(b) >= 5:                # BrtSSTItem: flags u8 + XLWideString
                    s, _o = _wstr(b, 1)
                    self.sst.append(s)

    def grid(self, index: int, max_rows: int = 200_000) -> list[dict[int, tuple[str, str]]]:
        """rows -> {col: (display, type)}; type n|s|b|e|f (f = formula, cached display)"""
        _n, part, _st = self.sheets[index]
        rows: dict[int, dict[int, tuple[str, str]]] = {}
        row = 0
        for t, b in records(self.z.read(part)):
            if t == 0 and len(b) >= 4:                     # BrtRowHdr
                row = struct.unpack_from("<I", b, 0)[0]
                if row >= max_rows:
                    break
                continue
            if t < 1 or t > 11 or len(b) < 8:
                continue
            col = struct.unpack_from("<I", b, 0)[0]
            v = b[8:]
            try:
                if t == 2:
                    cell = (_num(_rk(struct.unpack_from("<I", v, 0)[0])), "n")
                elif t in (3, 11):
                    cell = (ERR.get(v[0], "#ERR"), "e" if t == 3 else "f")
                elif t in (4, 10):
                    cell = ("TRUE" if v[0] else "FALSE", "b" if t == 4 else "f")
                elif t in (5, 9):
                    cell = (_num(struct.unpack_from("<d", v, 0)[0]), "n" if t == 5 else "f")
                elif t in (6, 8):
                    cell = (_wstr(v, 0)[0], "s" if t == 6 else "f")
                elif t == 7:
                    i = struct.unpack_from("<I", v, 0)[0]
                    cell = (self.sst[i] if i < len(self.sst) else "", "s")
                else:
                    continue
            except (struct.error, IndexError):
                continue
            rows.setdefault(row, {})[col] = cell
        if not rows:
            return []
        out = [dict() for _ in range(max(rows) + 1)]
        for r, cells in rows.items():
            out[r] = cells
        return out


def read_sheets(data: bytes, max_rows: int = 200_000) -> list[tuple[str, list[list]]]:
    x = Xlsb(data)
    out = []
    for i, (name, _p, _s) in enumerate(x.sheets):
        g = x.grid(i, max_rows)
        out.append((name, [[r.get(c, ("", ""))[0] for c in range(max(r) + 1)] if r else [] for r in g]))
    return out


def _core(data: bytes) -> dict:
    from ..docs import _core_props
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            meta, _c = _core_props(z)
            if any(n.endswith("vbaProject.bin") for n in z.namelist()):
                meta["macros"] = True
                meta["contains_macros"] = True
            return meta
    except Exception:  # noqa: BLE001
        return {}


def extract_xlsb(data: bytes, opts) -> dict:
    meta = _core(data)
    sheets = read_sheets(data, getattr(opts, "max_sheet_rows", 20_000))
    parts = []
    for name, grid in sheets:
        parts.append(f"=== Sheet: {name} ===")
        for row in grid:
            line = "\t".join(row).rstrip("\t")
            if line:
                parts.append(line)
    meta["sheets"] = [n for n, _ in sheets]
    from .ooxml import vba_from_package
    vt, vm = vba_from_package(data)
    meta.update(vm)
    text = "\n".join(parts) + (("\n\n" + vt) if vt else "")
    return result(text, "full", "Excel binary workbook (XLSB): cell values of every sheet extracted (formula "
                  "results shown; formula text not decoded).", meta)
