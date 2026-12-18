"""Shared helpers for the Windows artifact parsers: time conversion, GUID/SID formatting, artifact construction.

Every Windows artifact carries ``data.source`` (artifact family, e.g. 'registry', 'evtx', 'prefetch') and a
``locator`` beginning with ``win:`` so the Windows feature (analyser/features/windows_artifacts.py) can find them.
All timestamps are UTC epoch seconds; values recorded by Windows in LOCAL time are flagged ``*_local`` and never
silently treated as UTC.
"""
from __future__ import annotations

import datetime as _dt
import struct
import uuid
from typing import Optional

from .. import art as _art

FILETIME_EPOCH = 11644473600
TS_MIN, TS_MAX = 315532800.0, 4102444800.0   # 1980 .. 2100: anything else is treated as "not set"


def art(type_: str, ts, title: str, data: dict, locator: str, source: str) -> dict:
    data = {"source": source, **{k: v for k, v in data.items() if v not in (None, "", [], {})}}
    return _art(type_, ts if ts is None or TS_MIN <= ts <= TS_MAX else None, title, data, "win:" + locator)


def filetime(v) -> Optional[float]:
    """FILETIME (100 ns since 1601-01-01 UTC) as int or 8 little-endian bytes -> epoch seconds (None if unset)."""
    if isinstance(v, (bytes, bytearray, memoryview)):
        if len(v) < 8:
            return None
        v = struct.unpack_from("<Q", v)[0]
    try:
        x = int(v)
    except (TypeError, ValueError):
        return None
    if x <= 0 or x == 0x7FFFFFFFFFFFFFFF or x == 0xFFFFFFFFFFFFFFFF:
        return None
    ts = x / 1e7 - FILETIME_EPOCH
    return ts if TS_MIN <= ts <= TS_MAX else None


def unix_ts(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if TS_MIN <= x <= TS_MAX else None


def systemtime(b: bytes, off: int = 0) -> Optional[_dt.datetime]:
    """SYSTEMTIME (16 bytes: year, month, dow, day, hour, minute, second, ms) -> naive datetime (no zone)."""
    if len(b) < off + 16:
        return None
    y, mo, _dow, d, h, mi, s, ms = struct.unpack_from("<8H", b, off)
    try:
        return _dt.datetime(y, mo, d, h, mi, s, ms * 1000)
    except ValueError:
        return None


def dos_datetime(d: int, t: int) -> Optional[_dt.datetime]:
    """FAT date/time (as stored in shell items; local time, 2-second resolution)."""
    if not d:
        return None
    try:
        return _dt.datetime(1980 + (d >> 9), (d >> 5) & 0xF, d & 0x1F, t >> 11, (t >> 5) & 0x3F, (t & 0x1F) * 2)
    except ValueError:
        return None


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def naive_iso(d: Optional[_dt.datetime]) -> Optional[str]:
    return d.strftime("%Y-%m-%d %H:%M:%S") if d else None


def guid(b: bytes, off: int = 0) -> Optional[str]:
    if len(b) < off + 16:
        return None
    return "{" + str(uuid.UUID(bytes_le=bytes(b[off:off + 16]))).upper() + "}"


def sid(b: bytes) -> Optional[str]:
    """Binary SID -> 'S-1-5-21-...'."""
    if len(b) < 8:
        return None
    rev, n = b[0], b[1]
    if len(b) < 8 + 4 * n:
        return None
    auth = int.from_bytes(b[2:8], "big")
    subs = struct.unpack_from("<%dI" % n, b, 8)
    return "S-%d-%d" % (rev, auth) + "".join("-%d" % s for s in subs)


def utf16z(b, off: int = 0, maxlen: Optional[int] = None) -> str:
    """NUL-terminated UTF-16LE string starting at off."""
    b = bytes(b)
    end = len(b) if maxlen is None else min(len(b), off + maxlen)
    i = off
    while i + 1 < end:
        if b[i] == 0 and b[i + 1] == 0:
            break
        i += 2
    return b[off:i].decode("utf-16-le", "replace")


def asciiz(b, off: int = 0, maxlen: Optional[int] = None) -> str:
    b = bytes(b)
    end = len(b) if maxlen is None else min(len(b), off + maxlen)
    i = b.find(b"\0", off, end)
    return b[off:(i if i >= 0 else end)].decode("cp1252", "replace")


def uuid1_info(g: Optional[str]) -> dict:
    """Droid GUIDs in LNK/Jump List tracker data are UUIDv1: node = MAC address of the creating machine."""
    if not g:
        return {}
    try:
        u = uuid.UUID(g.strip("{}"))
    except ValueError:
        return {}
    if u.version != 1:
        return {}
    mac = "%012x" % u.node
    ts = (u.time - 0x01B21DD213814000) / 1e7
    out = {"mac": ":".join(mac[i:i + 2] for i in range(0, 12, 2))}
    if TS_MIN <= ts <= TS_MAX:
        out["time"] = ts
    return out


class Capped:
    """Artifact list with a hard cap (extra records are counted, not stored)."""

    def __init__(self, limit: int):
        self.items: list = []
        self.limit = max(1, int(limit or 1))
        self.dropped = 0

    def add(self, a: Optional[dict]) -> Optional[int]:
        if a is None:
            return None
        if len(self.items) >= self.limit:
            self.dropped += 1
            return None
        self.items.append(a)
        return len(self.items) - 1


# ------------------------------------------------------------------ Windows time zones
def _s32(v) -> int:
    v = int(v or 0) & 0xFFFFFFFF
    return v - (1 << 32) if v >= 1 << 31 else v


def tz_from_registry(vals: dict) -> dict:
    """SYSTEM\\...\\Control\\TimeZoneInformation values -> normalised zone description (minutes, rules)."""
    def rule(b):
        if not isinstance(b, (bytes, bytearray)) or len(b) < 16:
            return None
        y, mo, dow, d, h, mi, s, ms = struct.unpack_from("<8H", b, 0)
        return {"month": mo, "dow": dow, "week": d, "hour": h, "minute": mi} if mo else None
    std, dst = rule(vals.get("StandardStart")), rule(vals.get("DaylightStart"))
    out = {
        "key_name": vals.get("TimeZoneKeyName") or None,
        "standard_name": vals.get("StandardName") or None,
        "daylight_name": vals.get("DaylightName") or None,
        "bias_minutes": _s32(vals.get("Bias")),
        "standard_bias_minutes": _s32(vals.get("StandardBias")),
        "daylight_bias_minutes": _s32(vals.get("DaylightBias")),
        "active_bias_minutes": _s32(vals["ActiveTimeBias"]) if vals.get("ActiveTimeBias") is not None else None,
        "dynamic_dst_disabled": bool(vals.get("DynamicDaylightTimeDisabled")),
        "standard_start": std, "daylight_start": dst,
    }
    b = -out["bias_minutes"]
    out["utc_offset"] = "UTC%s%02d:%02d" % ("+" if b >= 0 else "-", abs(b) // 60, abs(b) % 60)
    out["iana_guess"] = WINDOWS_TZ_IANA.get(out["key_name"] or "")
    return out


def _nth_dow(year: int, rule: dict) -> _dt.datetime:
    mo, dow, week = rule["month"], rule["dow"], rule["week"]
    first = _dt.date(year, mo, 1)
    # Python weekday: Monday=0; Windows: Sunday=0
    delta = (dow - (first.weekday() + 1) % 7) % 7
    d = first + _dt.timedelta(days=delta + 7 * (max(1, week) - 1))
    while d.month != mo:
        d -= _dt.timedelta(days=7)
    return _dt.datetime(year, mo, d.day, rule["hour"], rule["minute"])


def local_to_utc(local: _dt.datetime, tz: dict) -> Optional[float]:
    """Convert a naive local datetime recorded by Windows into epoch UTC using the SYSTEM hive's zone rules."""
    if local is None or not tz:
        return None
    bias = tz.get("bias_minutes") or 0
    std, dst = tz.get("standard_start"), tz.get("daylight_start")
    extra = tz.get("standard_bias_minutes") or 0
    if std and dst and not tz.get("dynamic_dst_disabled_all"):
        try:
            ds, ss = _nth_dow(local.year, dst), _nth_dow(local.year, std)
            in_dst = (ds <= local < ss) if ds < ss else not (ss <= local < ds)
            if in_dst:
                extra = tz.get("daylight_bias_minutes") or 0
        except (ValueError, KeyError):
            pass
    utc = local + _dt.timedelta(minutes=bias + extra)
    return utc.replace(tzinfo=_dt.timezone.utc).timestamp()


WINDOWS_TZ_IANA = {
    "India Standard Time": "Asia/Kolkata", "UTC": "Etc/UTC", "GMT Standard Time": "Europe/London",
    "Greenwich Standard Time": "Atlantic/Reykjavik", "W. Europe Standard Time": "Europe/Berlin",
    "Central Europe Standard Time": "Europe/Budapest", "Romance Standard Time": "Europe/Paris",
    "Central European Standard Time": "Europe/Warsaw", "E. Europe Standard Time": "Europe/Chisinau",
    "FLE Standard Time": "Europe/Kiev", "GTB Standard Time": "Europe/Bucharest", "Russian Standard Time": "Europe/Moscow",
    "Turkey Standard Time": "Europe/Istanbul", "Israel Standard Time": "Asia/Jerusalem",
    "Arabian Standard Time": "Asia/Dubai", "Arab Standard Time": "Asia/Riyadh", "Iran Standard Time": "Asia/Tehran",
    "Afghanistan Standard Time": "Asia/Kabul", "Pakistan Standard Time": "Asia/Karachi",
    "Sri Lanka Standard Time": "Asia/Colombo", "Nepal Standard Time": "Asia/Kathmandu",
    "Bangladesh Standard Time": "Asia/Dhaka", "Myanmar Standard Time": "Asia/Yangon",
    "SE Asia Standard Time": "Asia/Bangkok", "China Standard Time": "Asia/Shanghai",
    "Singapore Standard Time": "Asia/Singapore", "Taipei Standard Time": "Asia/Taipei",
    "Tokyo Standard Time": "Asia/Tokyo", "Korea Standard Time": "Asia/Seoul",
    "AUS Eastern Standard Time": "Australia/Sydney", "E. Australia Standard Time": "Australia/Brisbane",
    "W. Australia Standard Time": "Australia/Perth", "New Zealand Standard Time": "Pacific/Auckland",
    "Eastern Standard Time": "America/New_York", "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver", "US Mountain Standard Time": "America/Phoenix",
    "Pacific Standard Time": "America/Los_Angeles", "Alaskan Standard Time": "America/Anchorage",
    "Hawaiian Standard Time": "Pacific/Honolulu", "Atlantic Standard Time": "America/Halifax",
    "Canada Central Standard Time": "America/Regina", "Mexico Standard Time": "America/Mexico_City",
    "Central Standard Time (Mexico)": "America/Mexico_City", "SA Pacific Standard Time": "America/Bogota",
    "E. South America Standard Time": "America/Sao_Paulo", "Argentina Standard Time": "America/Buenos_Aires",
    "South Africa Standard Time": "Africa/Johannesburg", "Egypt Standard Time": "Africa/Cairo",
    "W. Central Africa Standard Time": "Africa/Lagos", "E. Africa Standard Time": "Africa/Nairobi",
    "Morocco Standard Time": "Africa/Casablanca", "N. Central Asia Standard Time": "Asia/Novosibirsk",
    "West Asia Standard Time": "Asia/Tashkent", "Central Asia Standard Time": "Asia/Almaty",
}
