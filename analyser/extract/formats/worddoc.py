"""Legacy Microsoft Word binary documents ([MS-DOC]): Word 97-2003 (incl. fast-saved / complex files),
Word 6/95 best effort, Word for Windows 1/2 and Windows Write / Word for DOS (contiguous 8-bit text).

Own implementation over olefile:
  * FIB -> piece table (Clx/PlcPcd) -> text in CP order, decoding compressed (8-bit) and Unicode pieces;
  * sub-documents by CP ranges: main text, footnotes, headers/footers (PlcfHdd stories), comments, endnotes,
    text boxes, header text boxes;
  * paragraph properties from PAPX FKPs (style index, in-table, row end) and character properties from CHPX FKPs
    (bold / italic / underline / picture location) -> structured paragraphs for the document view;
  * style sheet (STSH) built-in style ids -> headings / title;
  * fields: keeps the displayed result, drops the instruction (HYPERLINK targets are collected);
  * inline pictures: PICF data in the Data stream (JPEG/PNG BLIPs).
"""
from __future__ import annotations

import bisect
import re
import struct
from typing import Optional

from .common import ole_meta, result, robust_strings

PARA, CELL = "\r", "\x07"


class DocError(Exception):
    pass


def _u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def _u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


# ------------------------------------------------------------------ FIB
class Fib:
    def __init__(self, wd: bytes):
        if len(wd) < 0x60:
            raise DocError("WordDocument stream too short")
        self.ident = _u16(wd, 0)
        self.nfib = _u16(wd, 2)
        self.lid = _u16(wd, 6)
        flags = _u16(wd, 0x0A)
        self.complex = bool(flags & 0x0004)
        self.encrypted = bool(flags & 0x0100)
        self.table = "1Table" if flags & 0x0200 else "0Table"
        self.fc_min, self.fc_mac = _u32(wd, 0x18), _u32(wd, 0x1C)
        self.fclcb: list[tuple[int, int]] = []
        self.ccp = {}
        if self.ident == 0xA5EC and self.nfib >= 0xC0 and _u16(wd, 32) in range(14, 200):
            pos = 32
            csw = _u16(wd, pos)
            pos += 2 + csw * 2
            cslw = _u16(wd, pos)
            lw = struct.unpack_from(f"<{cslw}i", wd, pos + 2)
            pos += 2 + cslw * 4
            cb = _u16(wd, pos)
            pos += 2
            n = min(cb, (len(wd) - pos) // 8)
            self.fclcb = [struct.unpack_from("<II", wd, pos + i * 8) for i in range(n)]
            names = ("text", "ftn", "hdd", "mcr", "atn", "edn", "txbx", "hdrtxbx")
            for i, k in enumerate(names):
                if 3 + i < len(lw):
                    self.ccp[k] = max(0, lw[3 + i])
            self.word97 = True
        else:
            # Word 6 / 95 FIB: fixed layout
            self.word97 = False
            names = ("text", "ftn", "hdd", "mcr", "atn", "edn", "txbx", "hdrtxbx")
            for i, k in enumerate(names):
                o = 0x34 + 4 * i
                self.ccp[k] = max(0, struct.unpack_from("<i", wd, o)[0]) if o + 4 <= len(wd) else 0

    def fc(self, idx: int) -> tuple[int, int]:
        if idx < len(self.fclcb):
            return self.fclcb[idx]
        return 0, 0


# Word 95 FIB offsets of (fc, lcb) pairs we need
_W6 = {"stshf": 0x60, "plcfbtechpx": 0xB8, "plcfbtepapx": 0xC0, "plcfhdd": 0xA8, "clx": 0x160}
# Word 97 FibRgFcLcb97 indices
_W8 = {"stshf": 1, "plcfhdd": 11, "plcfbtechpx": 12, "plcfbtepapx": 13, "clx": 33}


def _fclcb(fib: Fib, wd: bytes, name: str) -> tuple[int, int]:
    if fib.word97:
        return fib.fc(_W8[name])
    o = _W6[name]
    if o + 8 <= len(wd):
        return struct.unpack_from("<II", wd, o)
    return 0, 0


# ------------------------------------------------------------------ piece table
def _pieces(fib: Fib, wd: bytes, table: bytes) -> list[tuple[int, int, int, bool]]:
    """[(cp_start, cp_end, fc_bytes_offset, compressed)]"""
    fc, lcb = _fclcb(fib, wd, "clx")
    clx = table[fc:fc + lcb] if lcb and fc + lcb <= len(table) else b""
    i = 0
    while i < len(clx) and clx[i] == 0x01:   # Prc (property modifiers): skip
        cb = _u16(clx, i + 1)
        i += 3 + cb
    if i < len(clx) and clx[i] == 0x02:
        lcbp = _u32(clx, i + 1)
        plc = clx[i + 5:i + 5 + lcbp]
        n = (lcbp - 4) // 12
        if n <= 0:
            raise DocError("empty piece table")
        cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
        out = []
        for k in range(n):
            pcd = plc[(n + 1) * 4 + k * 8:(n + 1) * 4 + (k + 1) * 8]
            fcv = _u32(pcd, 2)
            if fib.word97:
                comp = bool(fcv & 0x40000000)
                off = (fcv & 0x3FFFFFFF) // 2 if comp else fcv
            else:
                comp, off = True, fcv
            if cps[k + 1] > cps[k]:
                out.append((cps[k], cps[k + 1], off, comp))
        return out
    if fib.word97:
        raise DocError("no piece table")
    # non-complex Word 6/95 file: contiguous 8-bit text from fcMin
    total = sum(fib.ccp.values()) or max(0, fib.fc_mac - fib.fc_min)
    return [(0, total, fib.fc_min, True)]


def _codepage(fib: Fib) -> str:
    lid = fib.lid & 0x3FF
    return {0x19: "cp1251", 0x22: "cp1251", 0x23: "cp1251", 0x02: "cp1251", 0x08: "cp1253", 0x1F: "cp1254",
            0x0D: "cp1255", 0x01: "cp1256", 0x1E: "cp874", 0x11: "cp932", 0x12: "cp949", 0x04: "cp936",
            0x05: "cp1250", 0x0E: "cp1250", 0x15: "cp1250", 0x1A: "cp1250", 0x1B: "cp1250", 0x24: "cp1250",
            0x25: "cp1257", 0x26: "cp1257", 0x27: "cp1257", 0x2A: "cp1258"}.get(lid, "cp1252")


# ------------------------------------------------------------------ FKPs
def _sprm_len(sprm: int, g: bytes, i: int) -> int:
    spra = sprm >> 13
    if spra in (0, 1):
        return 1
    if spra in (2, 4, 5):
        return 2
    if spra == 3:
        return 4
    if spra == 7:
        return 3
    if sprm in (0xD608, 0xD606):   # sprmTDefTable / sprmTDefTable10: 2-byte length
        return (_u16(g, i) + 1) if i + 2 <= len(g) else 0
    if sprm == 0xC615:              # sprmPChgTabs
        n = g[i] if i < len(g) else 0
        return 1 + (n if n != 255 else 0)
    return 1 + (g[i] if i < len(g) else 0)


def _sprms(g: bytes):
    i = 0
    while i + 2 <= len(g):
        sprm = _u16(g, i)
        i += 2
        ln = _sprm_len(sprm, g, i)
        if ln <= 0:
            break
        yield sprm, g[i:i + ln]
        i += ln


def _bte(table: bytes, fc: int, lcb: int) -> list[int]:
    if not lcb or fc + lcb > len(table):
        return []
    n = (lcb - 4) // 8
    return [x & 0x3FFFFF for x in struct.unpack_from(f"<{n}I", table, fc + (n + 1) * 4)]


def _papx_runs(fib: Fib, wd: bytes, table: bytes) -> list[tuple[int, int, dict]]:
    out = []
    fc, lcb = _fclcb(fib, wd, "plcfbtepapx")
    if not fib.word97:
        return out
    for pn in _bte(table, fc, lcb):
        page = wd[pn * 512:(pn + 1) * 512]
        if len(page) < 512:
            continue
        crun = page[511]
        if not crun or (crun + 1) * 4 + crun * 13 > 511:
            continue
        fcs = struct.unpack_from(f"<{crun + 1}I", page, 0)
        for k in range(crun):
            boff = page[(crun + 1) * 4 + k * 13] * 2
            props = {"istd": 0}
            if boff:
                cb = page[boff]
                if cb == 0:
                    cb2 = page[boff + 1]
                    g = page[boff + 2:boff + 2 + cb2 * 2]
                else:
                    g = page[boff + 1:boff + 1 + 2 * cb - 1]
                if len(g) >= 2:
                    props["istd"] = _u16(g, 0)
                    for sprm, op in _sprms(g[2:]):
                        if sprm == 0x2416 and op:
                            props["intbl"] = bool(op[0])
                        elif sprm == 0x2417 and op:
                            props["ttp"] = bool(op[0])
                        elif sprm == 0x6649 and len(op) >= 4:   # sprmPItap (table depth)
                            props["intbl"] = props.get("intbl") or _u32(op, 0) > 0
                        elif sprm in (0x244B, 0x244C) and op:  # sprmPFInnerTableCell / sprmPFInnerTtp
                            props["intbl"] = True
                            if sprm == 0x244C and op[0]:
                                props["ttp"] = True
                        elif sprm == 0x2461 and op:            # sprmPJc80 alignment
                            props["jc"] = op[0]
                        elif sprm == 0x2403 and op:            # sprmPJc
                            props["jc"] = op[0]
                        elif sprm == 0x260A and op:            # sprmPIlvl (list level)
                            props["ilvl"] = op[0]
                        elif sprm == 0x460B and len(op) >= 2:  # sprmPIlfo (list)
                            props["ilfo"] = _u16(op, 0)
            out.append((fcs[k], fcs[k + 1], props))
    out.sort(key=lambda r: r[0])
    return out


def _chpx_runs(fib: Fib, wd: bytes, table: bytes) -> list[tuple[int, int, dict]]:
    out = []
    fc, lcb = _fclcb(fib, wd, "plcfbtechpx")
    if not fib.word97:
        return out
    for pn in _bte(table, fc, lcb):
        page = wd[pn * 512:(pn + 1) * 512]
        if len(page) < 512:
            continue
        crun = page[511]
        if not crun or (crun + 1) * 4 + crun > 511:
            continue
        fcs = struct.unpack_from(f"<{crun + 1}I", page, 0)
        for k in range(crun):
            off = page[(crun + 1) * 4 + k] * 2
            props: dict = {}
            if off:
                cb = page[off]
                g = page[off + 1:off + 1 + cb]
                for sprm, op in _sprms(g):
                    if not op:
                        continue
                    if sprm == 0x0835:
                        props["b"] = op[0] in (1, 0x81)
                    elif sprm == 0x0836:
                        props["i"] = op[0] in (1, 0x81)
                    elif sprm == 0x2A3E:
                        props["u"] = op[0] != 0
                    elif sprm == 0x0837:
                        props["s"] = op[0] in (1, 0x81)
                    elif sprm == 0x083C:     # sprmCFVanish (hidden)
                        props["hidden"] = op[0] in (1, 0x81)
                    elif sprm == 0x6A03 and len(op) >= 4:   # sprmCPicLocation
                        props["pic"] = _u32(op, 0)
                    elif sprm == 0x0806 and op[0]:            # sprmCFData
                        props["data"] = True
                    elif sprm == 0x0855 and op[0]:            # sprmCFSpec
                        props["spec"] = True
            out.append((fcs[k], fcs[k + 1], props))
    out.sort(key=lambda r: r[0])
    return out


class _RunIndex:
    def __init__(self, runs):
        self.runs = runs
        self.starts = [r[0] for r in runs]

    def at(self, fc: int) -> tuple[dict, int]:
        """props at fc and the fc where that run ends."""
        i = bisect.bisect_right(self.starts, fc) - 1
        if 0 <= i < len(self.runs) and self.runs[i][0] <= fc < self.runs[i][1]:
            return self.runs[i][2], self.runs[i][1]
        nxt = self.starts[i + 1] if i + 1 < len(self.starts) else 1 << 62
        return {}, nxt


# ------------------------------------------------------------------ styles
def _styles(fib: Fib, wd: bytes, table: bytes) -> dict[int, tuple[int, str]]:
    """istd -> (sti, name)"""
    out: dict[int, tuple[int, str]] = {}
    fc, lcb = _fclcb(fib, wd, "stshf")
    if not lcb or fc + lcb > len(table) or not fib.word97:
        return out
    st = table[fc:fc + lcb]
    try:
        cb_stshi = _u16(st, 0)
        cstd = _u16(st, 2)
        cb_base = _u16(st, 4)
        pos = 2 + cb_stshi
        for istd in range(min(cstd, 4000)):
            if pos + 2 > len(st):
                break
            cb = _u16(st, pos)
            std = st[pos + 2:pos + 2 + cb]
            pos += 2 + cb
            if not cb or len(std) < cb_base + 2:
                continue
            sti = _u16(std, 0) & 0x0FFF
            cch = _u16(std, cb_base)
            name = std[cb_base + 2:cb_base + 2 + cch * 2].decode("utf-16-le", "replace")
            out[istd] = (sti, name)
    except struct.error:
        pass
    return out


def _heading(style: Optional[tuple[int, str]]) -> int:
    if not style:
        return 0
    sti, name = style
    if 1 <= sti <= 9:
        return sti
    low = name.lower()
    m = re.match(r"(heading|überschrift|titre|titolo|título|kop)\s*(\d)", low)
    if m:
        return int(m.group(2))
    if sti == 62 or low == "title":
        return 1
    return 0


# ------------------------------------------------------------------ text model
class Para:
    __slots__ = ("runs", "props")

    def __init__(self):
        self.runs: list[list] = []   # [text, b, i, u, s, pic_offset|None]
        self.props: dict = {}

    def text(self) -> str:
        return "".join(r[0] for r in self.runs)


def _read_chars(wd: bytes, pieces, cp0: int, cp1: int, cpg: str, chpx: _RunIndex, papx: _RunIndex,
                max_chars: int) -> list[Para]:
    """Paragraphs for CP range [cp0, cp1)."""
    paras: list[Para] = []
    cur = Para()
    produced = 0
    for (a, b, off, comp) in pieces:
        if b <= cp0 or a >= cp1:
            continue
        s, e = max(a, cp0), min(b, cp1)
        width = 1 if comp else 2
        fc = off + (s - a) * width
        fc_end = off + (e - a) * width
        while fc < fc_end:
            props, run_end = chpx.at(fc) if chpx.runs else ({}, fc_end)
            seg_end = min(fc_end, max(run_end, fc + width))
            raw = wd[fc:seg_end]
            if comp:
                txt = raw.decode(cpg, "replace")
            else:
                txt = raw[: len(raw) & ~1].decode("utf-16-le", "replace")
            if not txt:
                break
            # split on paragraph marks so each paragraph gets its PAPX
            start_fc = fc
            pieces_txt = re.split(r"([\r\x07])", txt)
            pos_chars = 0
            for chunk in pieces_txt:
                if chunk in ("\r", "\x07"):
                    mark_fc = start_fc + pos_chars * width
                    cur.props = papx.at(mark_fc)[0] if papx.runs else {}
                    if chunk == "\x07":
                        cur.runs.append(["\x07", False, False, False, False, None])
                        if not papx.runs:
                            cur.props = {"intbl": True}
                    paras.append(cur)
                    cur = Para()
                    pos_chars += 1
                    continue
                if chunk:
                    if not props.get("hidden"):
                        cur.runs.append([chunk, props.get("b", False), props.get("i", False), props.get("u", False),
                                         props.get("s", False), props.get("pic") if props.get("spec") else None])
                    pos_chars += len(chunk)
                    produced += len(chunk)
            fc = seg_end
            if produced > max_chars:
                break
        if produced > max_chars:
            break
    if cur.runs:
        paras.append(cur)
    return paras


_FIELD_URL = re.compile(r'HYPERLINK\s+(?:\\l\s+)?"([^"]+)"', re.I)


def _resolve_fields(paras: list[Para], links: list) -> None:
    """Drop field instructions (between 0x13 and 0x14/0x15) keeping results; record hyperlink targets."""
    depth_stack: list[dict] = []   # each: {"mode": "code"|"result", "code": str}
    for p in paras:
        for r in p.runs:
            t = r[0]
            if not any(c in t for c in "\x13\x14\x15") and not depth_stack:
                continue
            out = []
            for ch in t:
                if ch == "\x13":
                    depth_stack.append({"mode": "code", "code": []})
                elif ch == "\x14":
                    if depth_stack:
                        f = depth_stack[-1]
                        f["mode"] = "result"
                        code = "".join(f["code"])
                        m = _FIELD_URL.search(code)
                        if m and len(links) < 500:
                            links.append(m.group(1))
                elif ch == "\x15":
                    if depth_stack:
                        f = depth_stack.pop()
                        if f["mode"] == "code":
                            code = "".join(f["code"])
                            m = _FIELD_URL.search(code)
                            if m and len(links) < 500:
                                links.append(m.group(1))
                elif depth_stack and depth_stack[-1]["mode"] == "code":
                    depth_stack[-1]["code"].append(ch)
                else:
                    out.append(ch)
            r[0] = "".join(out)


_CTRL = {"\x07": "\t", "\x0b": "\n", "\x0c": "\n", "\x1e": "-", "\x1f": "", "\x02": "", "\x05": "", "\x08": "",
         "\x01": "", "\x04": "", "\x03": "", "\x00": "", "\xa0": " "}
_CTRL_RE = re.compile("[" + "".join(re.escape(k) for k in _CTRL) + "]")


def _clean(t: str) -> str:
    return _CTRL_RE.sub(lambda m: _CTRL[m.group()], t)


def _paras_text(paras: list[Para]) -> str:
    lines = []
    for p in paras:
        t = p.text()
        if p.props.get("ttp") or (t.endswith("\x07") and t.strip("\x07") == "" and p.props.get("intbl")):
            # row end mark: close the row
            if lines and lines[-1].endswith("\t"):
                lines[-1] = lines[-1].rstrip("\t")
            continue
        if p.props.get("intbl") and t.endswith("\x07"):
            t = t[:-1]
            if lines and lines[-1].endswith("\t") and lines[-1] != "":
                lines[-1] += _clean(t) + "\t"
            else:
                lines.append(_clean(t) + "\t")
            continue
        lines.append(_clean(t))
    return "\n".join(x.rstrip("\t") for x in lines)


# ------------------------------------------------------------------ pictures
def _picture(data_stream: bytes, off: int) -> Optional[tuple[str, bytes]]:
    if not data_stream or off + 6 > len(data_stream):
        return None
    lcb = _u32(data_stream, off)
    blob = data_stream[off:off + min(lcb, 32 * 1024 * 1024)]
    for sig, ct, end in ((b"\xff\xd8\xff", "image/jpeg", b"\xff\xd9"), (b"\x89PNG\r\n\x1a\n", "image/png", b"IEND")):
        i = blob.find(sig)
        if i >= 0:
            j = blob.rfind(end)
            if j > i:
                return ct, blob[i:j + (2 if ct == "image/jpeg" else 8)]
    return None


# ------------------------------------------------------------------ main
class WordDoc:
    """Parsed Word 97-2003/95 document."""

    def __init__(self, ole, max_chars: int = 5_000_000):
        wd = ole.openstream("WordDocument").read()
        self.fib = fib = Fib(wd)
        if fib.encrypted:
            raise DocError("encrypted")
        table = b""
        for name in (fib.table, "1Table", "0Table"):
            if ole.exists(name):
                table = ole.openstream(name).read()
                break
        self.data_stream = ole.openstream("Data").read() if ole.exists("Data") else b""
        cpg = "cp1252" if fib.word97 else _codepage(fib)
        pieces = _pieces(fib, wd, table)
        try:
            chpx = _RunIndex(_chpx_runs(fib, wd, table))
            papx = _RunIndex(_papx_runs(fib, wd, table))
            self.styles = _styles(fib, wd, table)
        except Exception:  # noqa: BLE001 - formatting is optional
            chpx, papx, self.styles = _RunIndex([]), _RunIndex([]), {}
        self.links: list[str] = []
        order = ("text", "ftn", "hdd", "mcr", "atn", "edn", "txbx", "hdrtxbx")
        self.subdocs: dict[str, list[Para]] = {}
        cp = 0
        for k in order:
            n = fib.ccp.get(k, 0)
            if n:
                self.subdocs[k] = _read_chars(wd, pieces, cp, cp + n, cpg, chpx, papx, max_chars)
                _resolve_fields(self.subdocs[k], self.links)
            cp += n
        if not fib.ccp.get("text") and pieces:
            self.subdocs["text"] = _read_chars(wd, pieces, 0, pieces[-1][1], cpg, chpx, papx, max_chars)
            _resolve_fields(self.subdocs["text"], self.links)
        # header/footer stories
        self.headers, self.footers = [], []
        hdd = self.subdocs.get("hdd") or []
        if hdd:
            self._split_hdd(fib, wd, table, pieces, cpg)

    def _split_hdd(self, fib, wd, table, pieces, cpg):
        fc, lcb = _fclcb(fib, wd, "plcfhdd")
        base = fib.ccp.get("text", 0) + fib.ccp.get("ftn", 0)
        if not lcb or fc + lcb > len(table):
            t = _paras_text(self.subdocs["hdd"]).strip()
            if t:
                self.headers.append(t)
            return
        n = lcb // 4
        cps = struct.unpack_from(f"<{n}I", table, fc)
        for i in range(6, n - 1):
            a, b = cps[i], cps[i + 1]
            if b <= a:
                continue
            ps = _read_chars(wd, pieces, base + a, base + b, cpg, _RunIndex([]), _RunIndex([]), 200000)
            _resolve_fields(ps, self.links)
            t = _paras_text(ps).strip()
            if not t:
                continue
            target = self.headers if (i - 6) % 6 in (0, 1, 4) else self.footers
            if t not in target:
                target.append(t)

    # -------------------------------------------------------------- outputs
    def text(self) -> str:
        parts = [_paras_text(self.subdocs.get("text", []))]
        labels = {"ftn": "Footnotes", "atn": "Comments", "edn": "Endnotes", "txbx": "Text boxes",
                  "hdrtxbx": "Header text boxes"}
        if self.headers:
            parts.append("[Headers]\n" + "\n".join(self.headers))
        if self.footers:
            parts.append("[Footers]\n" + "\n".join(self.footers))
        if not self.headers and not self.footers and self.subdocs.get("hdd"):
            t = _paras_text(self.subdocs["hdd"]).strip()
            if t:
                parts.append("[Headers/Footers]\n" + t)
        for k, lab in labels.items():
            if self.subdocs.get(k):
                t = _paras_text(self.subdocs[k]).strip()
                if t:
                    parts.append(f"[{lab}]\n{t}")
        return "\n\n".join(p for p in parts if p)

    def html(self, max_images: int = 200) -> tuple[str, dict]:
        import base64
        import html as H
        out: list[str] = []
        stats = {"images": 0, "tables": 0}
        row: list[str] = []
        rows: list[str] = []
        cell: list[str] = []

        def runs_html(p: Para) -> str:
            buf = []
            for t, b, i, u, s, pic in p.runs:
                if pic is not None and "\x01" in t and stats["images"] < max_images:
                    img = _picture(self.data_stream, pic)
                    if img:
                        stats["images"] += 1
                        buf.append(f'<img alt="" src="data:{img[0]};base64,{base64.b64encode(img[1]).decode()}">')
                    t = t.replace("\x01", "")
                t = H.escape(_clean(t.replace("\x07", ""))).replace("\n", "<br>")
                if not t:
                    continue
                if b:
                    t = f"<b>{t}</b>"
                if i:
                    t = f"<i>{t}</i>"
                if u:
                    t = f"<u>{t}</u>"
                if s:
                    t = f"<s>{t}</s>"
                buf.append(t)
            return "".join(buf)

        def flush_table():
            nonlocal rows
            if rows:
                out.append("<table>" + "".join(rows) + "</table>")
                stats["tables"] += 1
                rows = []

        in_list = False
        for p in self.subdocs.get("text", []):
            t = p.text()
            intbl = p.props.get("intbl")
            if intbl:
                if p.props.get("ttp"):
                    if cell:
                        row.append("<br>".join(cell))
                        cell = []
                    rows.append("<tr>" + "".join(f"<td>{c or '&nbsp;'}</td>" for c in row) + "</tr>")
                    row = []
                    continue
                cell.append(runs_html(p))
                if t.endswith("\x07"):
                    row.append("<br>".join(x for x in cell if x))
                    cell = []
                continue
            if row or cell:
                if cell:
                    row.append("<br>".join(cell))
                rows.append("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>")
                row, cell = [], []
            flush_table()
            body = runs_html(p)
            lvl = _heading(self.styles.get(p.props.get("istd", 0)))
            is_list = p.props.get("ilfo")
            if is_list and not in_list:
                out.append("<ul>")
                in_list = True
            elif not is_list and in_list:
                out.append("</ul>")
                in_list = False
            if is_list:
                out.append(f"<li>{body or '&nbsp;'}</li>")
                continue
            align = {1: "center", 2: "right", 3: "justify"}.get(p.props.get("jc"))
            st = f' style="text-align:{align}"' if align else ""
            if lvl:
                out.append(f"<h{min(lvl, 6)}{st}>{body}</h{min(lvl, 6)}>")
            elif "\x0c" in t and not body.strip():
                out.append('<hr class="page-break">')
            else:
                out.append(f"<p{st}>{body or '&nbsp;'}</p>")
        if in_list:
            out.append("</ul>")
        if row or cell:
            if cell:
                row.append("<br>".join(cell))
            rows.append("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>")
        flush_table()
        for k, lab in (("ftn", "Footnotes"), ("edn", "Endnotes"), ("atn", "Comments"), ("txbx", "Text boxes")):
            ps = self.subdocs.get(k) or []
            t = _paras_text(ps).strip()
            if t:
                out.append(f"<hr><h4>{lab}</h4>" + "".join(f"<p>{H.escape(x)}</p>" for x in t.split("\n") if x.strip()))
        return "".join(out), stats


def extract_doc(ole, opts) -> dict:
    meta, created = ole_meta(ole)
    max_chars = getattr(opts, "max_text_chars", 5_000_000)
    try:
        doc = WordDoc(ole, max_chars)
    except DocError as e:
        if str(e) == "encrypted":
            return result("", "detected", "Encrypted Word document", meta, status="encrypted",
                          status_detail="password-protected Word document (RC4/XOR)", doc_time=created)
        raise
    text = doc.text()
    if not text.strip() or not (101 <= doc.fib.nfib <= 0x0400):
        raise DocError(f"implausible FIB (nFib {doc.fib.nfib}) or empty text")
    meta["word_version"] = "97-2003" if doc.fib.word97 else "6.0/95"
    meta["nfib"] = doc.fib.nfib
    if doc.fib.complex:
        meta["fast_saved"] = True
    if doc.links:
        meta["hyperlinks"] = list(dict.fromkeys(doc.links))[:200]
    level, note = "full", "Word binary document: body, headers/footers, footnotes, comments and text boxes extracted."
    if not doc.fib.word97:
        level, note = "text", "Word 6/95 document: text extracted (formatting not decoded)."
    return result(text[:max_chars], level, note, meta, doc_time=created)


# ------------------------------------------------------------------ non-OLE Word 1/2, Word for DOS, Windows Write
def extract_write(data: bytes, opts) -> dict:
    """Windows Write (.wri), Word for DOS and Word for Windows 1.x/2.x: 8-bit text from 128 (or fcMin) to fcMac."""
    meta: dict = {}
    if len(data) < 0x20:
        return result(robust_strings(data), "detected", "File too short for a Word/Write header")
    magic = _u16(data, 0)
    if magic in (0xBE31, 0xBE32):            # Write / Word for DOS
        fc_mac = _u32(data, 14)
        body = data[128:fc_mac] if 128 < fc_mac <= len(data) else data[128:]
        meta["format_variant"] = "Windows Write / Word for DOS"
    elif magic in (0xA59B, 0xA59C, 0xA5DB):   # Word for Windows 1.x / 2.x
        fc_min, fc_mac = _u32(data, 0x18), _u32(data, 0x1C)
        body = data[fc_min:fc_mac] if 0 < fc_min < fc_mac <= len(data) else data[0x180:]
        meta["format_variant"] = "Word for Windows 1.x/2.x"
    else:
        return result(robust_strings(data), "detected", "Unrecognised legacy Word variant: strings indexed")
    text = body.decode("cp1252", "replace")
    text = _clean(text.replace("\r\n", "\n").replace("\r", "\n"))
    text = re.sub(r"[\x00-\x08\x0e-\x1f]", "", text)
    return result(text[: getattr(opts, "max_text_chars", 5_000_000)], "text",
                  f"{meta['format_variant']}: text extracted (formatting not decoded).", meta)
