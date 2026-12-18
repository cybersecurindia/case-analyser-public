"""Charset resolution for mail: aliases seen in real mail, lenient fallbacks and an ISCII decoder.

``decode(data, label) -> (text, used_label)`` never raises. Unknown / missing labels fall back to
UTF-8 when valid, then to statistical detection (textutil.decode_bytes).
"""
from __future__ import annotations

import codecs
import re

ALIASES = {
    "iso-8859-8-i": "iso-8859-8", "iso-8859-6-i": "iso-8859-6", "iso-8859-8-e": "iso-8859-8",
    "x-sjis": "shift_jis", "shift-jis": "shift_jis", "sjis": "shift_jis", "windows-31j": "cp932",
    "ks_c_5601-1987": "cp949", "ks_c_5601": "cp949", "ksc5601": "cp949", "euc-kr": "cp949",
    "gb2312": "gb18030", "gbk": "gb18030", "x-gbk": "gb18030", "cp936": "gb18030", "x-euc-cn": "gb18030",
    "big5": "big5hkscs", "x-x-big5": "big5hkscs", "big5-hkscs": "big5hkscs",
    "windows-874": "cp874", "tis-620": "cp874", "iso-8859-11": "cp874",
    "x-mac-roman": "mac_roman", "macintosh": "mac_roman", "x-mac-cyrillic": "mac_cyrillic",
    "unicode-1-1-utf-7": "utf-7", "x-unicode20utf8": "utf-8", "utf8": "utf-8", "unicode-1-1-utf-8": "utf-8",
    "x-user-defined": "latin-1", "iso-8859-1": "cp1252", "latin1": "cp1252", "us-ascii": "cp1252",
    "ascii": "cp1252", "ansi_x3.4-1968": "cp1252", "default": "cp1252", "x-unknown": "", "unknown": "",
    "unknown-8bit": "", "x-unknown-8bit": "", "8bit": "", "charset": "", "none": "", "binary": "",
    "utf-16": "utf-16", "unicode": "utf-16", "ucs-2": "utf-16", "x-mac-devanagari": "iscii-dev",
    "koi8": "koi8-r", "windows-1252": "cp1252", "cp-850": "cp850", "x-cp1250": "cp1250", "x-cp1251": "cp1251",
}
ISCII_LABELS = {
    "iscii": "dev", "iscii-91": "dev", "iscii-dev": "dev", "x-iscii-de": "dev", "x-iscii-dev": "dev",
    "iscii-bng": "bng", "x-iscii-be": "bng", "iscii-asm": "bng", "x-iscii-as": "bng",
    "iscii-pnj": "pnj", "x-iscii-pa": "pnj", "iscii-gjr": "gjr", "x-iscii-gu": "gjr",
    "iscii-ori": "ori", "x-iscii-or": "ori", "iscii-tml": "tml", "x-iscii-ta": "tml",
    "iscii-tlg": "tlg", "x-iscii-te": "tlg", "iscii-knd": "knd", "x-iscii-ka": "knd",
    "iscii-mlm": "mlm", "x-iscii-ma": "mlm",
}
_SCRIPT_BASE = {"dev": 0x0900, "bng": 0x0980, "pnj": 0x0A00, "gjr": 0x0A80, "ori": 0x0B00, "tml": 0x0B80,
                "tlg": 0x0C00, "knd": 0x0C80, "mlm": 0x0D00}
_ATR = {0x42: "dev", 0x43: "bng", 0x44: "tml", 0x45: "tlg", 0x46: "bng", 0x47: "ori", 0x48: "knd", 0x49: "mlm",
        0x4A: "gjr", 0x4B: "pnj"}
# ISCII-91 -> Devanagari offsets (code point - 0x0900); None = special handling
_ISCII = {0xA1: 0x01, 0xA2: 0x02, 0xA3: 0x03, 0xA4: 0x05, 0xA5: 0x06, 0xA6: 0x07, 0xA7: 0x08, 0xA8: 0x09,
          0xA9: 0x0A, 0xAA: 0x0B, 0xAB: 0x0E, 0xAC: 0x0F, 0xAD: 0x10, 0xAE: 0x0D, 0xAF: 0x12, 0xB0: 0x13,
          0xB1: 0x14, 0xB2: 0x11, 0xB3: 0x15, 0xB4: 0x16, 0xB5: 0x17, 0xB6: 0x18, 0xB7: 0x19, 0xB8: 0x1A,
          0xB9: 0x1B, 0xBA: 0x1C, 0xBB: 0x1D, 0xBC: 0x1E, 0xBD: 0x1F, 0xBE: 0x20, 0xBF: 0x21, 0xC0: 0x22,
          0xC1: 0x23, 0xC2: 0x24, 0xC3: 0x25, 0xC4: 0x26, 0xC5: 0x27, 0xC6: 0x28, 0xC7: 0x29, 0xC8: 0x2A,
          0xC9: 0x2B, 0xCA: 0x2C, 0xCB: 0x2D, 0xCC: 0x2E, 0xCD: 0x2F, 0xCE: 0x5F, 0xCF: 0x30, 0xD0: 0x31,
          0xD1: 0x32, 0xD2: 0x33, 0xD3: 0x34, 0xD4: 0x35, 0xD5: 0x36, 0xD6: 0x37, 0xD7: 0x38, 0xD8: 0x39,
          0xDA: 0x3E, 0xDB: 0x3F, 0xDC: 0x40, 0xDD: 0x41, 0xDE: 0x42, 0xDF: 0x43, 0xE0: 0x46, 0xE1: 0x47,
          0xE2: 0x48, 0xE3: 0x45, 0xE4: 0x4A, 0xE5: 0x4B, 0xE6: 0x4C, 0xE7: 0x49, 0xE8: 0x4D, 0xE9: 0x3C,
          **{0xF1 + i: 0x66 + i for i in range(10)}}
_NUKTA_COMBO = {0xA1: 0x50, 0xA6: 0x0C, 0xA7: 0x61, 0xDB: 0x62, 0xDC: 0x63, 0xAA: 0x60, 0xDF: 0x44, 0xEA: 0x3D}


def decode_iscii(data: bytes, script: str = "dev") -> str:
    out: list[str] = []
    base = _SCRIPT_BASE.get(script, 0x0900)
    i, n = 0, len(data)
    while i < n:
        b = data[i]
        if b < 0x80:
            out.append(chr(b))
            i += 1
            continue
        nxt = data[i + 1] if i + 1 < n else None
        if b == 0xEF and nxt is not None:      # ATR: script switch
            s = _ATR.get(nxt & 0x7F if nxt >= 0x80 else nxt)
            if s:
                base = _SCRIPT_BASE[s]
            i += 2
            continue
        if b == 0xEA:                           # danda / double danda / avagraha
            if nxt == 0xE9:
                out.append(chr(base + 0x3D))
                i += 2
                continue
            if nxt == 0xEA:
                out.append("\u0965")
                i += 2
                continue
            out.append("\u0964")
            i += 1
            continue
        if b == 0xE8 and nxt in (0xE8, 0xE9):   # explicit / soft halant
            out.append(chr(base + 0x4D) + ("\u200c" if nxt == 0xE8 else "\u200d"))
            i += 2
            continue
        if b == 0xD9:                           # INV (invisible consonant)
            out.append("\u200d")
            i += 1
            continue
        if nxt == 0xE9 and b in _NUKTA_COMBO:
            out.append(chr(base + _NUKTA_COMBO[b]))
            i += 2
            continue
        off = _ISCII.get(b)
        out.append(chr(base + off) if off is not None else "\ufffd")
        i += 1
    return "".join(out)


def resolve(label: str | None) -> str | None:
    """Python codec name for a MIME charset label; '' = unknown (detect); None = no label."""
    if label is None:
        return None
    lab = label.strip().strip("\"'").lower()
    lab = re.sub(r"[\s;].*$", "", lab)
    if not lab:
        return ""
    if lab in ISCII_LABELS:
        return "iscii-" + ISCII_LABELS[lab]
    if lab in ALIASES:
        return ALIASES[lab]
    try:
        return codecs.lookup(lab).name
    except LookupError:
        lab2 = re.sub(r"^(x-|cs)", "", lab)
        try:
            return codecs.lookup(lab2).name
        except LookupError:
            return ""


def decode(data: bytes, label: str | None) -> tuple[str, str]:
    if data is None:
        return "", ""
    codec = resolve(label)
    if codec and codec.startswith("iscii-"):
        return decode_iscii(data, codec[6:]), codec
    if codec:
        try:
            return data.decode(codec), codec
        except UnicodeDecodeError:
            pass
        except LookupError:
            codec = ""
        # labelled charset is wrong (common: UTF-8 labelled iso-8859-1/us-ascii)
        try:
            return data.decode("utf-8"), "utf-8 (label " + (label or "") + " wrong)"
        except UnicodeDecodeError:
            return data.decode(codec, "replace"), codec
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    from ..textutil import decode_bytes
    t, enc = decode_bytes(data)
    return t, f"{enc} (detected)"
