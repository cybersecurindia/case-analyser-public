"""Small text helpers: encoding detection, binary test, strings extraction, dates."""
from __future__ import annotations

import codecs
import datetime as _dt
import re
from typing import Optional

_CTRL = bytes(range(0, 9)) + b"\x0b\x0e\x0f" + bytes(range(0x10, 0x1b)) + bytes(range(0x1c, 0x20))


def _utf16_guess(b: bytes) -> Optional[str]:
    n = min(len(b), 4096) & ~1
    if n < 8:
        return None
    even = b[0:n:2].count(0)
    odd = b[1:n:2].count(0)
    half = n // 2
    if odd > 0.4 * half and even < 0.05 * half:
        return "utf-16-le"
    if even > 0.4 * half and odd < 0.05 * half:
        return "utf-16-be"
    return None


def looks_binary(head: bytes) -> bool:
    b = head[:8192]
    if not b:
        return False
    if b.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return False
    if _utf16_guess(b):
        return False
    if b"\x00" in b:
        return True
    ctrl = sum(1 for c in b if c in _CTRL)
    return ctrl > 0.05 * len(b)


def detect_encoding(b: bytes) -> str:
    if b.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if b.startswith(codecs.BOM_UTF32_LE) or b.startswith(codecs.BOM_UTF32_BE):
        return "utf-32"
    if b.startswith(codecs.BOM_UTF16_LE) or b.startswith(codecs.BOM_UTF16_BE):
        return "utf-16"
    g = _utf16_guess(b)
    if g:
        return g
    sample = b[:262144]
    try:
        dec = codecs.getincrementaldecoder("utf-8")()
        dec.decode(sample, final=len(sample) == len(b))
        return "utf-8"
    except UnicodeDecodeError:
        pass
    return _guess_legacy(sample[:65536])


def _guess_legacy(sample: bytes) -> str:
    """Non-UTF-8 text: charset-normalizer (MIT) picks among Windows/ISO/DOS/CJK code pages; fallback cp1252."""
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(sample, cp_isolation=None, preemptive_behaviour=True).best()
        if best is not None and best.encoding:
            enc = best.encoding
            if enc in ("ascii",):
                return "cp1252"
            if enc in ("cp1250", "cp1257", "cp1254", "iso8859_2", "iso8859_15", "latin_1", "iso8859_9", "cp850",
                       "mac_roman", "mac_latin2", "iso8859_13", "iso8859_4") and (best.language or "Unknown") in (
                    "English", "Unknown", "French", "German", "Spanish", "Italian", "Portuguese", "Dutch", "Danish",
                    "Swedish", "Norwegian", "Finnish", "Indonesian", "Malay"):
                return "cp1252"
            codecs.lookup(enc)
            return enc
    except Exception:  # noqa: BLE001
        pass
    return "cp1252"


def decode_bytes(b: bytes, final: bool = True, encoding: Optional[str] = None) -> tuple[str, str]:
    enc = encoding or detect_encoding(b)
    try:
        dec = codecs.getincrementaldecoder(enc)(errors="replace")
        return dec.decode(b, final=final), enc
    except LookupError:
        return b.decode("cp1252", "replace"), "cp1252"


_ASCII_RUN = re.compile(rb"[\x20-\x7e\t]{5,}")
_U16_RUN = re.compile(rb"(?:[\x20-\x7e\t]\x00){5,}")


def strings(b: bytes, min_len: int = 5, limit: int = 2_000_000) -> str:
    """Printable ASCII and UTF-16LE runs (like `strings -el` + `strings`)."""
    out, total = [], 0
    for m in _ASCII_RUN.finditer(b):
        if len(m.group()) >= min_len:
            out.append(m.group().decode("ascii", "replace"))
            total += len(out[-1])
            if total > limit:
                break
    if total <= limit:
        for m in _U16_RUN.finditer(b):
            s = m.group().decode("utf-16-le", "replace")
            out.append(s)
            total += len(s)
            if total > limit:
                break
    return "\n".join(out)


_WS = re.compile(r"[ \t\u00a0]+")
_NL = re.compile(r"\n{3,}")


def tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _WS.sub(" ", text)
    text = "\n".join(ln.strip() for ln in text.split("\n"))
    return _NL.sub("\n\n", text).strip()


def to_epoch(d) -> Optional[float]:
    """datetime (naive = UTC) -> epoch seconds."""
    if d is None:
        return None
    try:
        if isinstance(d, (int, float)):
            return float(d)
        if isinstance(d, _dt.date) and not isinstance(d, _dt.datetime):
            d = _dt.datetime(d.year, d.month, d.day)
        if d.tzinfo is None:
            d = d.replace(tzinfo=_dt.timezone.utc)
        ts = d.timestamp()
        if ts < -2208988800 or ts > 4102444800:  # 1900..2100 sanity
            return None
        return ts
    except Exception:
        return None


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None


_ISO_RE = re.compile(r"(\d{4})-?(\d{2})-?(\d{2})(?:[T ](\d{2}):?(\d{2})(?::?(\d{2})(?:[.,]\d+)?)?)?\s*"
                     r"(Z|[+-]\d{2}:?\d{2})?")


def parse_iso(s: str) -> Optional[float]:
    if not s:
        return None
    m = _ISO_RE.search(str(s).strip())
    if not m:
        return None
    y, mo, d, hh, mi, ss, tz = m.groups()
    try:
        dt = _dt.datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0))
    except ValueError:
        return None
    off = 0
    if tz and tz != "Z":
        tz = tz.replace(":", "")
        off = (int(tz[1:3]) * 3600 + int(tz[3:5]) * 60) * (1 if tz[0] == "+" else -1)
    ts = to_epoch(dt)
    return None if ts is None else ts - off


_PDF_DATE = re.compile(r"D?:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?\s*([Zz+\-])?\s*(\d{2})?'?(\d{2})?")


def parse_pdf_date(s) -> Optional[float]:
    if s is None:
        return None
    if isinstance(s, _dt.datetime):
        return to_epoch(s)
    m = _PDF_DATE.match(str(s).strip())
    if not m:
        return None
    y, mo, d, hh, mi, ss, sign, th, tm = m.groups()
    try:
        dt = _dt.datetime(int(y), int(mo or 1), int(d or 1), int(hh or 0), int(mi or 0), int(ss or 0))
    except ValueError:
        return None
    ts = to_epoch(dt)
    if ts is None:
        return None
    if sign in ("+", "-") and th:
        off = int(th) * 3600 + int(tm or 0) * 60
        ts -= off if sign == "+" else -off
    return ts
