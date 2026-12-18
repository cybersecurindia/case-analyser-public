"""Timestamp conversion presets for examiner-defined (custom) artifacts.

Every conversion returns ``(epoch_seconds_utc | None, basis)``. ``basis`` is a short human note recorded next to the
value so a reader can see how a raw number or string became a UTC time (e.g. ``'unix_ms'`` or
``'iso: no offset, assumed +05:30 (definition)'``).

Presets (raw value -> UTC):
  unix_s        seconds since 1970-01-01 UTC
  unix_ms       milliseconds since 1970-01-01 UTC                  (Android content providers, Java, JS)
  unix_us       microseconds since 1970-01-01 UTC                  (Firefox places)
  unix_ns       nanoseconds since 1970-01-01 UTC
  webkit_us     microseconds since 1601-01-01 UTC                  (Chrome / WebKit / Electron apps)
  cocoa_s       seconds since 2001-01-01 UTC                       (Apple Cocoa / Core Data, NSDate)
  cocoa_ns      nanoseconds since 2001-01-01 UTC                   (iOS sms.db / chat.db since iOS 11)
  dotnet_ticks  100-ns ticks since 0001-01-01                      (.NET DateTime.Ticks; kind assumed UTC)
  filetime      100-ns intervals since 1601-01-01 UTC              (Windows FILETIME)
  iso           ISO-8601 text; offset honoured, otherwise the definition's timezone (default UTC) is applied
  format        strptime() format given in ``format``; timezone as for iso
  auto          number unit decided by magnitude (1970..2100 window), ISO text otherwise

The plausible window is 1970-01-01 .. 2100-01-01; anything outside returns None with the basis explaining why, so
a wrong preset shows up as "out of range" in the live test instead of silently producing 1601 or 2338 dates.
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Optional

WEBKIT_EPOCH = 11644473600          # 1601-01-01 -> 1970-01-01, seconds
COCOA_EPOCH = 978307200             # 2001-01-01 -> 1970-01-01, seconds
DOTNET_EPOCH_TICKS = 621355968000000000
TS_MIN, TS_MAX = 0.0, 4102444800.0  # 1970 .. 2100

PRESETS = {
    "unix_s": "Unix seconds (since 1970-01-01 UTC)",
    "unix_ms": "Unix milliseconds",
    "unix_us": "Unix microseconds",
    "unix_ns": "Unix nanoseconds",
    "webkit_us": "WebKit/Chrome microseconds since 1601-01-01",
    "cocoa_s": "Apple Cocoa seconds since 2001-01-01",
    "cocoa_ns": "Apple Cocoa nanoseconds since 2001-01-01",
    "dotnet_ticks": ".NET ticks (100 ns since 0001-01-01)",
    "filetime": "Windows FILETIME (100 ns since 1601-01-01)",
    "iso": "ISO-8601 text",
    "format": "Text with a strptime format",
    "auto": "Automatic (number unit by magnitude, else ISO text)",
}
NUMERIC = {"unix_s", "unix_ms", "unix_us", "unix_ns", "webkit_us", "cocoa_s", "cocoa_ns", "dotnet_ticks", "filetime"}

_TZ_RE = re.compile(r"^(?:UTC|GMT)?\s*([+-])(\d{1,2}):?(\d{2})?$", re.I)


def parse_tz(tz: Optional[str]) -> tuple[Optional[_dt.tzinfo], str]:
    """'UTC' | '+05:30' | 'UTC+5:30' | 'IST' (only a few unambiguous names) -> tzinfo."""
    if not tz or str(tz).strip().upper() in ("UTC", "Z", "GMT"):
        return _dt.timezone.utc, "UTC"
    s = str(tz).strip()
    named = {"IST": "+05:30", "PKT": "+05:00", "NPT": "+05:45", "BST": "+01:00", "CET": "+01:00", "EST": "-05:00",
             "PST": "-08:00", "JST": "+09:00", "SGT": "+08:00"}
    s2 = named.get(s.upper(), s)
    m = _TZ_RE.match(s2)
    if not m:
        raise ValueError(f"Unsupported timezone {tz!r}: use UTC or an offset such as +05:30")
    sign = -1 if m.group(1) == "-" else 1
    mins = sign * (int(m.group(2)) * 60 + int(m.group(3) or 0))
    if abs(mins) > 14 * 60:
        raise ValueError(f"Timezone offset out of range: {tz!r}")
    return _dt.timezone(_dt.timedelta(minutes=mins)), s2


def _num(v) -> Optional[float]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, (bytes, bytearray)):
        return None
    s = str(v).strip()
    if re.fullmatch(r"[+-]?\d+(\.\d+)?", s):
        return float(s) if "." in s else float(int(s))
    return None


def _ok(ts: Optional[float], basis: str) -> tuple[Optional[float], str]:
    if ts is None:
        return None, basis
    if not (TS_MIN < ts < TS_MAX):
        return None, f"{basis}: out of range (1970-2100) - check the preset"
    return round(ts, 6), basis


def _int(v) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    s = str(v).strip()
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    f = _num(v)
    return int(f) if f is not None else None


def convert(v, preset: str = "auto", tz: Optional[str] = None, fmt: Optional[str] = None) -> tuple[Optional[float], str]:
    if v is None or v == "":
        return None, ""
    preset = preset or "auto"
    if preset in NUMERIC:
        if preset in ("dotnet_ticks", "filetime", "unix_ns", "cocoa_ns", "webkit_us", "unix_us"):
            x = _int(v)                       # big integers: keep exact (float loses ns precision)
            if x is None:
                return None, f"{preset}: not a number"
            if preset == "unix_ns":
                return _ok(x / 1e9, preset)
            if preset == "unix_us":
                return _ok(x / 1e6, preset)
            if preset == "webkit_us":
                return _ok(x / 1e6 - WEBKIT_EPOCH, preset) if x > 0 else (None, f"{preset}: zero/negative")
            if preset == "cocoa_ns":
                return _ok(x / 1e9 + COCOA_EPOCH, preset)
            if preset == "dotnet_ticks":
                return _ok((x - DOTNET_EPOCH_TICKS) / 1e7, preset)
            return _ok(x / 1e7 - WEBKIT_EPOCH, preset) if x > 0 else (None, f"{preset}: zero/negative")
        x = _num(v)
        if x is None:
            return None, f"{preset}: not a number"
        if preset == "unix_s":
            return _ok(x, preset)
        if preset == "unix_ms":
            return _ok(x / 1e3, preset)
        if preset == "cocoa_s":
            return _ok(x + COCOA_EPOCH, preset)
    if preset == "auto":
        x = _num(v)
        if x is not None:
            if x >= 1e17:
                return _ok(x / 1e9, "auto: unix_ns")
            if x >= 1e16:
                return _ok(x / 1e6 - WEBKIT_EPOCH, "auto: webkit_us")
            if x >= 1e14:
                return _ok(x / 1e6, "auto: unix_us")
            if x >= 1e11:
                return _ok(x / 1e3, "auto: unix_ms")
            return _ok(x, "auto: unix_s")
        return convert(v, "iso", tz)
    s = v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else str(v)
    s = s.strip()
    tzinfo, tzlabel = parse_tz(tz)
    if preset == "format":
        if not fmt:
            return None, "format: no format given"
        try:
            d = _dt.datetime.strptime(s, fmt)
        except ValueError as e:
            return None, f"format: {e}"
    elif preset == "iso":
        t = s.replace("Z", "+00:00").replace("z", "+00:00")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d", t[:12]):
            t = t[:10] + "T" + t[11:]
        t = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", t)
        t = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d+)", r"\1.\2", t)          # log4j style 10:00:00,123
        m = re.match(r"^(.*?\.\d{1,6})\d*(.*)$", t)       # fromisoformat < 3.11 accepts at most 6 decimals
        if m:
            t = m.group(1) + m.group(2)
        try:
            d = _dt.datetime.fromisoformat(t)
        except ValueError:
            return None, "iso: not an ISO-8601 time"
    else:
        raise ValueError(f"Unknown timestamp preset {preset!r}")
    if d.tzinfo is None:
        d = d.replace(tzinfo=tzinfo)
        basis = f"{preset}: no offset in value, {tzlabel} applied (definition)"
    else:
        basis = f"{preset}: offset in value"
    return _ok(d.timestamp(), basis)
