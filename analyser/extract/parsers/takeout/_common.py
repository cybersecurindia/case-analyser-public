"""Shared helpers for the Google Takeout parsers: timestamps, streaming JSON, artifact construction.

Every Takeout artifact carries ``data.product`` (canonical English product name) and a ``locator`` beginning with
``takeout:`` so the Takeout feature (analyser/features/takeout.py) can find and group them.
"""
from __future__ import annotations

import codecs
import datetime as _dt
import json
import re
from typing import BinaryIO, Iterator, Optional

from .. import art as _art

WEBKIT_EPOCH = 11644473600
TS_MIN, TS_MAX = 0.0, 4102444800.0   # 1970 .. 2100


def art(type_: str, ts, title: str, data: dict, locator: str, product: str) -> dict:
    data = {"product": product, **{k: v for k, v in data.items() if v not in (None, "", [], {})}}
    return _art(type_, ts, title, data, "takeout:" + locator)


# ------------------------------------------------------------------ timestamps
def num_ts(v) -> Optional[float]:
    """Epoch seconds from a number of unknown unit, decided by magnitude (valid for 1970..2100):
    >= 1e17 ns · >= 1e16 WebKit/Chrome µs since 1601 · >= 1e14 Unix µs · >= 1e11 Unix ms · else Unix s."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x != x or x <= 0:
        return None
    if x >= 1e17:
        ts = x / 1e9
    elif x >= 1e16:
        ts = x / 1e6 - WEBKIT_EPOCH
    elif x >= 1e14:
        ts = x / 1e6
    elif x >= 1e11:
        ts = x / 1e3
    else:
        ts = x
    return ts if TS_MIN < ts < TS_MAX else None


def webkit_ts(v) -> Optional[float]:
    """Chrome/WebKit microseconds since 1601-01-01 UTC."""
    try:
        x = int(v)
    except (TypeError, ValueError):
        return None
    if x <= 0:
        return None
    ts = x / 1e6 - WEBKIT_EPOCH
    return ts if TS_MIN < ts < TS_MAX else None


_TZ_ABBR = {"UTC": 0, "GMT": 0, "Z": 0, "IST": 330, "PST": -480, "PDT": -420, "MST": -420, "MDT": -360,
            "CST": -360, "CDT": -300, "EST": -300, "EDT": -240, "BST": 60, "CET": 60, "CEST": 120, "EET": 120,
            "EEST": 180, "JST": 540, "SGT": 480, "AEST": 600, "AEDT": 660, "PKT": 300, "NPT": 345, "BDT": 360,
            "GST": 240, "WIB": 420, "HKT": 480, "KST": 540}
_MONTHS = {}
for _i, _names in enumerate((
        "jan january janv januar enero gennaio janeiro जनवरी जन",
        "feb february feb février fevrier februar febrero febbraio fevereiro फ़रवरी फरवरी फ़र फर",
        "mar march mars märz marz marzo março मार्च",
        "apr april avr avril abril aprile अप्रैल अप्रै",
        "may mai mayo maggio maio मई",
        "jun june juin juni junio giugno junho जून",
        "jul july juil juillet juli julio luglio julho जुलाई जुल",
        "aug august août aout agosto अगस्त अग",
        "sep sept september septembre septiembre settembre setembro सितंबर सितम्बर सित",
        "oct october octobre oktober octubre ottobre outubro अक्तूबर अक्टूबर अक्तू अक्टू",
        "nov november novembre noviembre novembro नवंबर नवम्बर नव",
        "dec december décembre decembre dezember diciembre dicembre dezembro दिसंबर दिसम्बर दिस"), 1):
    for _n in _names.split():
        _MONTHS.setdefault(_n, _i)

_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?\s*(Z|[+-]\d{2}:?\d{2})?$")
_TEXT_DT = re.compile(
    r"(?P<a>\d{1,2})\s*(?P<m1>[^\W\d_][^\s\d,.:/()-]*)\.?,?\s+(?P<y1>\d{4})"            # 8 Apr 2026 / 8 अप्रैल 2026
    r"|(?P<m2>[^\W\d_][^\s\d,.:/()-]*)\.?\s+(?P<b>\d{1,2}),?\s+(?P<y2>\d{4})"           # Apr 8, 2026
    r"|(?P<y3>\d{4})-(?P<mo3>\d{1,2})-(?P<d3>\d{1,2})"                    # 2026-04-08
    r"|(?P<d4>\d{1,2})[/.-](?P<mo4>\d{1,2})[/.-](?P<y4>\d{4})", re.U)     # 08/04/2026 (day first: India)
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?(?:[.,]\d+)?\s*([AaPp]\.?\s?[Mm]\.?|पूर्वाह्न|अपराह्न)?")
_TZ_TAIL = re.compile(r"(?:\b([A-Z]{1,5})\b|(?:GMT|UTC)?\s*([+-])(\d{1,2}):?(\d{2})?)\s*$")


def month_no(s: str) -> Optional[int]:
    s = (s or "").strip(". ").lower()
    if s in _MONTHS:
        return _MONTHS[s]
    if len(s) >= 3 and s[:3] in _MONTHS:
        return _MONTHS[s[:3]]
    return None


def parse_date_text(s: str) -> Optional[_dt.date]:
    """A calendar date in free text: 'Wednesday, 8 Apr 2026', 'Apr 8, 2026', '2026-04-08', '08/04/2026'."""
    if not s:
        return None
    for m in _TEXT_DT.finditer(str(s)):
        try:
            if m.group("a"):
                mo = month_no(m.group("m1"))
                d, y = int(m.group("a")), int(m.group("y1"))
            elif m.group("m2"):
                mo = month_no(m.group("m2"))
                d, y = int(m.group("b")), int(m.group("y2"))
            elif m.group("y3"):
                y, mo, d = int(m.group("y3")), int(m.group("mo3")), int(m.group("d3"))
            else:
                d, mo, y = int(m.group("d4")), int(m.group("mo4")), int(m.group("y4"))
                if mo > 12 and d <= 12:
                    d, mo = mo, d
            if mo:
                return _dt.date(y, mo, d)
        except ValueError:
            continue
    return None


def parse_ts(v) -> tuple[Optional[float], str]:
    """(epoch seconds, basis) for any Takeout time value: numbers (s/ms/µs/WebKit), numeric strings,
    ISO-8601 with or without offset, and human dates such as 'Wednesday, 8 April 2026 at 10:15:00 UTC' or
    '8 Apr 2026, 10:15:03 IST'. Basis says how the zone was known ('utc', 'offset', 'zone <abbr>',
    'no zone: as recorded')."""
    if v is None or v == "":
        return None, ""
    if isinstance(v, dict):
        for k in ("timestamp", "time", "formatted"):
            if v.get(k):
                return parse_ts(v[k])
        return None, ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return num_ts(v), "utc"
    s = str(v).strip()
    if re.fullmatch(r"\d{9,19}(\.\d+)?", s):
        return num_ts(s), "utc"
    if _ISO_RE.match(s):
        try:
            d = _dt.datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T", 1))
        except ValueError:
            d = None
        if d is not None:
            basis = "utc" if d.tzinfo is not None and d.utcoffset() == _dt.timedelta(0) else \
                "offset" if d.tzinfo is not None else "no zone: as recorded"
            if d.tzinfo is None:
                d = d.replace(tzinfo=_dt.timezone.utc)
            ts = d.timestamp()
            return (ts if TS_MIN < ts < TS_MAX else None), basis
    day = parse_date_text(s)
    if not day:
        return None, ""
    hh = mm = ss = 0
    rest = s
    tm = None
    for tm in _TIME.finditer(s):
        pass
    if tm:
        hh, mm, ss = int(tm.group(1)), int(tm.group(2)), int(tm.group(3) or 0)
        ap = (tm.group(4) or "").lower().replace(".", "").replace(" ", "")
        if ap in ("pm", "अपराह्न") and hh < 12:
            hh += 12
        elif ap in ("am", "पूर्वाह्न") and hh == 12:
            hh = 0
        rest = s[tm.end():]
    off, basis = None, "no zone: as recorded"
    z = _TZ_TAIL.search(rest.strip()) if rest.strip() else None
    if z:
        if z.group(1) and z.group(1).upper() in _TZ_ABBR:
            off = _TZ_ABBR[z.group(1).upper()]
            basis = "utc" if off == 0 else f"zone {z.group(1).upper()}"
        elif z.group(2):
            off = (int(z.group(3)) * 60 + int(z.group(4) or 0)) * (1 if z.group(2) == "+" else -1)
            basis = "offset"
    try:
        d = _dt.datetime(day.year, day.month, day.day, min(hh, 23), min(mm, 59), min(ss, 59),
                         tzinfo=_dt.timezone(_dt.timedelta(minutes=off or 0)))
    except ValueError:
        return None, ""
    ts = d.timestamp()
    return (ts if TS_MIN < ts < TS_MAX else None), basis


def ts_of(v) -> Optional[float]:
    return parse_ts(v)[0]


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


# ------------------------------------------------------------------ coordinates
_LATLNG = re.compile(r"(?:geo:)?\s*([+-]?\d{1,3}(?:\.\d+)?)\s*°?\s*,\s*([+-]?\d{1,3}(?:\.\d+)?)\s*°?")


def latlng(v) -> Optional[tuple[float, float]]:
    """(lat, lon) from E7 dicts, {'latitude','longitude'}, 'lat°, lng°' strings and 'geo:lat,lng' URIs."""
    if v is None:
        return None
    lat = lon = None
    if isinstance(v, dict):
        if "latitudeE7" in v or "latE7" in v:
            try:
                lat = int(v.get("latitudeE7", v.get("latE7"))) / 1e7
                lon = int(v.get("longitudeE7", v.get("lngE7", v.get("lonE7")))) / 1e7
            except (TypeError, ValueError):
                return None
        elif "latitude" in v or "lat" in v:
            try:
                lat = float(v.get("latitude", v.get("lat")))
                lon = float(v.get("longitude", v.get("lng", v.get("lon"))))
            except (TypeError, ValueError):
                return None
        else:
            for k in ("latLng", "LatLng", "point", "placeLocation", "location"):
                if v.get(k) is not None:
                    return latlng(v[k])
            return None
    elif isinstance(v, str):
        m = _LATLNG.search(v)
        if not m:
            return None
        lat, lon = float(m.group(1)), float(m.group(2))
    else:
        return None
    if lat is None or lon is None:
        return None
    if lat > 90 or lat < -90:          # some E7 values overflowed int32 in old exports
        lat = lat - 429.4967296 if lat > 0 else lat + 429.4967296
    if lon > 180 or lon < -180:
        lon = lon - 429.4967296 if lon > 0 else lon + 429.4967296
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return round(lat, 7), round(lon, 7)


# ------------------------------------------------------------------ streaming JSON
class _Stream:
    def __init__(self, f: BinaryIO, chunk: int):
        self.f = f
        self.chunk = chunk
        self.dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.buf = ""
        self.pos = 0
        self.eof = False
        self.first = True

    def more(self, n: int | None = None) -> bool:
        if self.eof:
            return False
        b = self.f.read(n or self.chunk)
        if not b:
            self.eof = True
            self.buf = self.buf[self.pos:] + self.dec.decode(b"", final=True)
            self.pos = 0
            return False
        s = self.dec.decode(b)
        if self.first and s:
            s = s.lstrip("\ufeff")
            self.first = False
        self.buf = self.buf[self.pos:] + s
        self.pos = 0
        return True

    def peek(self) -> str:
        while True:
            buf, pos, n = self.buf, self.pos, len(self.buf)
            while pos < n and buf[pos] in " \t\r\n":
                pos += 1
            self.pos = pos
            if pos < n:
                return buf[pos]
            if not self.more():
                return ""

    def take(self) -> str:
        c = self.peek()
        if c:
            self.pos += 1
        return c

    def value(self, decoder=json.JSONDecoder()):
        self.peek()
        grow = self.chunk
        while True:
            try:
                v, end = decoder.raw_decode(self.buf, self.pos)
                if end < len(self.buf) or self.eof:
                    self.pos = end
                    return v
            except json.JSONDecodeError:
                if self.eof:
                    raise
            grow = min(grow * 2, 64 * 1024 * 1024)
            if not self.more(grow) and not self.buf[self.pos:].strip():
                raise json.JSONDecodeError("unexpected end of data", self.buf, self.pos)


def iter_json(f: BinaryIO, chunk: int = 1 << 20) -> Iterator[tuple[Optional[str], object, bool]]:
    """Stream a JSON document without loading it whole. Yields ``(key, value, is_element)``:

    * top-level array            -> (None, element, True) for each element
    * top-level object, key: [ ] -> (key, element, True) for each element of that array
    * top-level object, key: v   -> (key, v, False) for any other value (decoded whole)

    Memory stays proportional to the largest single element (plus one read chunk)."""
    s = _Stream(f, chunk)
    c = s.take()
    if c == "[":
        yield from _iter_array(s, None)
        return
    if c != "{":
        if c:
            s.pos -= 1
            yield None, s.value(), False
        return
    while True:
        c = s.peek()
        if c == "}" or not c:
            return
        if c == ",":
            s.take()
            continue
        key = s.value()
        if s.take() != ":":
            raise json.JSONDecodeError("expected ':'", s.buf, s.pos)
        if s.peek() == "[":
            s.take()
            yield from _iter_array(s, str(key))
        else:
            yield str(key), s.value(), False


def _iter_array(s: _Stream, key):
    while True:
        c = s.peek()
        if c == "]":
            s.take()
            return
        if not c:
            return
        if c == ",":
            s.take()
            continue
        yield key, s.value(), True


def head_text(head: bytes) -> str:
    return head.decode("utf-8", "replace").lstrip("\ufeff")


def load_json(opener, limit: int):
    """Whole-document JSON for small files (None if larger than ``limit`` or invalid)."""
    with opener() as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        return None
    try:
        return json.loads(data.decode("utf-8-sig", "replace"))
    except ValueError:
        return None


def clip(s, n: int = 500) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[: n - 1] + "…"
