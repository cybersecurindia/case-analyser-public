"""Value-level classifiers for the App Finder column profiler.

Every function is pure and deterministic. ``tags_of(value)`` returns the set of tags one cell value carries; the
profiler aggregates them per column (fraction of non-null sampled values carrying each tag). Tags:

  ts:<fmt>      number / text that is a plausible time (1995-01-01 .. now + 1 year) in format <fmt>
                (unix_s, unix_ms, unix_us, unix_ns, cocoa_s, cocoa_ns, webkit_us, filetime, iso, rfc2822, dmy, ymd_slash)
  prose         free text: several words, mostly letters (Latin, Devanagari and other Indic scripts, CJK ...)
  word          a single token of letters
  name          looks like a person / contact name (1-4 words, letters only, <= 40 chars)
  phone         phone number (Indian national / E.164 / international, via analyser.extract.entities.norm_phone)
  email, jid, upi, url, handle, path, media, json, protobuf, image, uuid, hexid
  lat, lon      decimal degrees with >= 4 decimals in range;  lat_e6/lon_e6, lat_e7/lon_e7: fixed-point integers
  bool          0/1/true/false
  money         positive number with at most 2 decimals, or a text amount (Rs / INR / rupee sign)
  int, float, numeric_text, zero, negative
"""
from __future__ import annotations

import json
import re
import time
import unicodedata

from ..entities import norm_phone

# plausibility window for times (seconds since 1970): 1995-01-01 .. now + 1 year
WIN_MIN = 788918400.0
WIN_MAX = time.time() + 366 * 86400
# Keep the window fixed for one process so profiles are reproducible within a run; the engine records it.
WEBKIT_EPOCH = 11644473600
COCOA_EPOCH = 978307200

NUM_FORMATS = ("unix_s", "unix_ms", "unix_us", "unix_ns", "cocoa_s", "cocoa_ns", "webkit_us", "filetime")
TEXT_FORMATS = ("iso", "rfc2822", "dmy", "ymd_slash")
# strptime patterns used to decode the non-ISO text formats (mapping "format" -> custom definition preset 'format')
STRPTIME = {"rfc2822": "%a, %d %b %Y %H:%M:%S %z", "dmy": "%d/%m/%Y %H:%M:%S", "dmy_hm": "%d/%m/%Y %H:%M",
            "ymd_slash": "%Y/%m/%d %H:%M:%S"}

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(?:[.,]\d+)?)?)?\s*(Z|[+-]\d{2}:?\d{2})?$")
_RFC = re.compile(r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun), \d{1,2} (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4} "
                  r"\d{2}:\d{2}:\d{2} ([+-]\d{4}|GMT|UTC)$")
_DMY = re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})[ T](\d{1,2}):(\d{2})(:\d{2})?$")
_YMD_SLASH = re.compile(r"^\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}$")
_NUMTXT = re.compile(r"^[+-]?\d+(\.\d+)?$")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,24}$")
_JID = re.compile(r"^[\w.+\-]+@(s\.whatsapp\.net|g\.us|broadcast|lid|c\.us|[\w\-]+\.(chat|im|xmpp)[\w.\-]*)(/\S*)?$", re.I)
_UPI = re.compile(r"^[A-Za-z0-9.\-_]{2,64}@[A-Za-z]{2,24}$")
_URL = re.compile(r"^(https?|ftp)://\S+$|^www\.[\w\-]+\.\S+$", re.I)
_HANDLE = re.compile(r"^@?[A-Za-z][A-Za-z0-9_.]{2,31}$")
_UUID = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.I)
_HEX = re.compile(r"^[0-9a-f]{16,128}$", re.I)
_PATH = re.compile(r"^(/|[A-Za-z]:\\|content://|file://|\.\.?/)\S*")
_MONEY_TXT = re.compile(r"^(?:₹|rs\.?|inr|\$|usd|€|£)\s*[+-]?[\d,]+(\.\d{1,2})?$|^[+-]?[\d,]+(\.\d{1,2})?\s*(?:₹|rs\.?|inr)$",
                        re.I)
MEDIA_EXT = {"jpg", "jpeg", "png", "gif", "webp", "heic", "bmp", "mp4", "3gp", "mov", "mkv", "avi", "webm", "opus", "ogg",
             "mp3", "m4a", "aac", "amr", "wav", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "apk", "zip", "vcf",
             "txt"}
STATIC_EXT = {"js", "css", "png", "jpg", "jpeg", "gif", "webp", "svg", "woff", "woff2", "ttf", "ico", "json", "mp4", "map"}


def _ts_formats(x: float, is_int: bool) -> list[str]:
    """Numeric time formats under which x falls inside the plausibility window."""
    out = []
    lo, hi = WIN_MIN, WIN_MAX
    if lo <= x <= hi:
        out.append("unix_s")
    if lo * 1e3 <= x <= hi * 1e3:
        out.append("unix_ms")
    if lo * 1e6 <= x <= hi * 1e6:
        out.append("unix_us")
    if lo * 1e9 <= x <= hi * 1e9:
        out.append("unix_ns")
    if max(lo - COCOA_EPOCH, 3e7) <= x <= hi - COCOA_EPOCH:          # >= 2002: tiny counters are not times
        out.append("cocoa_s")
    if 3e16 <= x <= (hi - COCOA_EPOCH) * 1e9:
        out.append("cocoa_ns")
    if is_int and (lo + WEBKIT_EPOCH) * 1e6 <= x <= (hi + WEBKIT_EPOCH) * 1e6:
        out.append("webkit_us")
    if is_int and (lo + WEBKIT_EPOCH) * 1e7 <= x <= (hi + WEBKIT_EPOCH) * 1e7:
        out.append("filetime")
    return out


def to_epoch(x, fmt: str):
    """Epoch seconds of a NUMERIC value in format fmt (no window check)."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return {"unix_s": x, "unix_ms": x / 1e3, "unix_us": x / 1e6, "unix_ns": x / 1e9, "cocoa_s": x + COCOA_EPOCH,
            "cocoa_ns": x / 1e9 + COCOA_EPOCH, "webkit_us": x / 1e6 - WEBKIT_EPOCH,
            "filetime": x / 1e7 - WEBKIT_EPOCH}.get(fmt)


def is_letter(ch: str) -> bool:
    if ch.isalpha():
        return True
    cat = unicodedata.category(ch)
    return cat in ("Mn", "Mc")          # Indic vowel signs / viramas belong to the word


def script_of(ch: str) -> str:
    o = ord(ch)
    if o < 0x250:
        return "latin"
    if 0x900 <= o <= 0x97F:
        return "devanagari"
    if 0x980 <= o <= 0xDFF:
        return "indic"                 # Bengali .. Sinhala blocks (Gurmukhi, Gujarati, Tamil, Telugu, Kannada ...)
    if 0x600 <= o <= 0x6FF:
        return "arabic"
    if 0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7AF:
        return "cjk"
    if 0x400 <= o <= 0x4FF:
        return "cyrillic"
    return "other"


def text_features(s: str) -> dict:
    letters = sum(1 for ch in s if is_letter(ch))
    words = s.split()
    scripts: dict = {}
    for ch in s:
        if is_letter(ch):
            k = script_of(ch)
            scripts[k] = scripts.get(k, 0) + 1
    return {"len": len(s), "letters": letters, "words": len(words), "spaces": s.count(" "),
            "digits": sum(1 for ch in s if ch.isdigit()), "scripts": scripts}


def _protobuf_like(b: bytes) -> bool:
    """Walks the whole buffer as protobuf wire format (field keys, varints, length-delimited). Heuristic."""
    if len(b) < 2 or len(b) > 1 << 20:
        return False
    i, n, fields = 0, len(b), 0
    while i < n:
        key, i = _varint(b, i)
        if key is None:
            return False
        wt, fn = key & 7, key >> 3
        if fn == 0 or fn > 536870911:
            return False
        if wt == 0:
            v, i = _varint(b, i)
            if v is None:
                return False
        elif wt == 1:
            i += 8
        elif wt == 2:
            ln, i = _varint(b, i)
            if ln is None or i + ln > n:
                return False
            i += ln
        elif wt == 5:
            i += 4
        else:
            return False
        fields += 1
    return i == n and fields >= 1


def _varint(b: bytes, i: int):
    v, shift = 0, 0
    while i < len(b) and shift < 64:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << shift
        if not c & 0x80:
            return v, i
        shift += 7
    return None, i


def _decimals(x: float) -> int:
    s = repr(float(x))
    if "e" in s or "E" in s:
        return 8
    return len(s.split(".")[1].rstrip("0")) if "." in s else 0


def numeric_tags(x, is_int: bool) -> set:
    t = set()
    if x == 0:
        t.add("zero")
        t.add("bool")
        return t | {"money_int"} if is_int else t
    if x < 0:
        t.add("negative")
    ax = abs(x)
    if is_int:
        t.add("int")
        if x in (0, 1):
            t.add("bool")
        s = str(int(ax))
        if (len(s) == 10 and s[0] in "6789") or (len(s) == 12 and s.startswith("91") and s[2] in "6789"):
            t.add("phone")
        if 1e5 <= ax <= 90e6:
            t.add("lat_e6")
        if 1e5 <= ax <= 180e6:
            t.add("lon_e6")
        if 1e6 <= ax <= 90e7:
            t.add("lat_e7")
        if 1e6 <= ax <= 180e7:
            t.add("lon_e7")
        if x > 0:
            t.add("money_int")
    else:
        t.add("float")
        d = _decimals(x)
        if d >= 4:
            if ax <= 90:
                t.add("lat")
            if ax <= 180:
                t.add("lon")
        if d <= 2 and x > 0:
            t.add("money")
    for f in _ts_formats(float(x), is_int):
        t.add("ts:" + f)
    return t


def tags_of(v) -> set:
    """Tags of one non-null cell value."""
    if isinstance(v, bool):
        return {"bool", "int"}
    if isinstance(v, int):
        return numeric_tags(v, True)
    if isinstance(v, float):
        if v == int(v) and abs(v) < 1e18:
            t = numeric_tags(v, False)
            t |= {"ts:" + f for f in _ts_formats(v, True)}
            return t
        return numeric_tags(v, False)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return blob_tags(bytes(v))
    s = str(v).strip()
    if not s:
        return {"empty"}
    return text_tags(s)


def blob_tags(b: bytes) -> set:
    t = {"blob"}
    if b[:3] == b"\xff\xd8\xff" or b[:8] == b"\x89PNG\r\n\x1a\n" or b[:4] in (b"GIF8", b"RIFF"):
        t.add("image")
        return t
    head = b[:1].strip()
    if head in (b"{", b"["):
        try:
            o = json.loads(b.decode("utf-8"))
            t.add("json")
            return t | _json_inner(o)
        except (ValueError, UnicodeDecodeError):
            pass
    if b[:2] == b"bp" and b.startswith(b"bplist"):
        t.add("plist")
        return t
    if _protobuf_like(b):
        t.add("protobuf")
        return t
    try:
        s = b.decode("utf-8")
        if s and sum(1 for ch in s if ch.isprintable() or ch in "\n\t") / len(s) > 0.95:
            t.discard("blob")
            t |= text_tags(s.strip()) | {"blob_text"}
    except UnicodeDecodeError:
        pass
    return t


def text_tags(s: str) -> set:
    t = {"text"}
    if _NUMTXT.match(s):
        t.add("numeric_text")
        is_int = "." not in s
        try:
            x = int(s) if is_int else float(s)
        except ValueError:
            return t
        if is_int and len(s.lstrip("+-")) >= 10:
            p = norm_phone(s)
            if p:
                t.add("phone")
        t |= {x for x in numeric_tags(x, is_int) if x.startswith("ts:") or x in ("money", "money_int", "lat", "lon",
                                                                                  "zero", "bool")}
        return t
    if len(s) <= 40:
        if _ISO.match(s):
            t.add("ts:iso")
            return t
        if _RFC.match(s):
            t.add("ts:rfc2822")
            return t
        if _YMD_SLASH.match(s):
            t.add("ts:ymd_slash")
            return t
        m = _DMY.match(s)
        if m and 1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 12:
            t.add("ts:dmy")
            return t
    if len(s) <= 320:
        if _EMAIL.match(s):
            t.add("jid" if _JID.match(s) else "email")
            return t
        if _JID.match(s):
            t.add("jid")
            return t
        if _UPI.match(s):
            t.add("upi")
            return t
        if _URL.match(s):
            t.add("url")
            u = s.lower().split("?", 1)[0].split("#", 1)[0]
            ext = u.rsplit(".", 1)[-1] if "." in u.rsplit("/", 1)[-1] else ""
            if ext in STATIC_EXT or "/api/" in u or "/v1/" in u or "/v2/" in u or "?" in s and len(s) > 200:
                t.add("resource_url")
            return t
        if _MONEY_TXT.match(s):
            t.add("money")
            return t
        if s[0] in "+(0123456789" and len(s) <= 24:
            p = norm_phone(s) if re.fullmatch(r"[+\d][\d \-().]{7,}", s) else None
            if p:
                t.add("phone")
                return t
        if _UUID.match(s):
            t.add("uuid")
            return t
        if _HEX.match(s):
            t.add("hexid")
            return t
        if _PATH.match(s) or ("/" in s and " " not in s and "." in s.rsplit("/", 1)[-1]):
            t.add("path")
            ext = s.rsplit(".", 1)[-1].lower() if "." in s.rsplit("/", 1)[-1] else ""
            if ext in MEDIA_EXT:
                t.add("media")
            return t
        if " " not in s and "." in s and s.rsplit(".", 1)[-1].lower() in MEDIA_EXT and len(s) <= 120:
            t.add("media")
            return t
    if s[0] in "{[":
        try:
            o = json.loads(s)
            t.add("json")
            return t | _json_inner(o)
        except ValueError:
            pass
    f = text_features(s)
    if f["len"] and f["letters"] / f["len"] >= 0.45:
        if f["words"] >= 2:
            t.add("prose")
            if f["words"] <= 4 and f["len"] <= 40 and not f["digits"] and _name_like(s):
                t.add("name")
        elif f["words"] == 1:
            t.add("word")
            if _HANDLE.match(s) and any(ch.isdigit() or ch in "_." for ch in s):
                t.add("handle")
            elif f["len"] <= 25 and not f["digits"] and _name_like(s):
                t.add("name")
    for sc in f["scripts"]:
        t.add("script:" + sc)
    return t


def _name_like(s: str) -> bool:
    parts = s.split()
    for p in parts:
        p = p.strip(".'-")
        if not p:
            return False
        if not all(is_letter(ch) or ch in ".'-" for ch in p):
            return False
        c = p[0]
        if c.isascii() and not c.isupper():
            return False
        if len(p) > 1 and p.isascii() and p.isupper():
            return False                  # ACTIVE / DEBIT: status codes, not names
    return True


JSON_TEXT_KEYS = ("text", "body", "message", "msg", "content", "caption")


def _json_inner(o) -> set:
    """Light decode of a JSON cell: a message-like string value contributes its own tags (prefixed 'json_')."""
    if isinstance(o, dict):
        for k in JSON_TEXT_KEYS:
            v = o.get(k)
            if isinstance(v, str) and v.strip():
                return {"json_text"} | {"json_" + x for x in text_tags(v.strip()) if x in ("prose", "word", "name")}
    return set()
