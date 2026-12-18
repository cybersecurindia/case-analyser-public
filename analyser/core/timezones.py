"""Time zones for device-local timestamps (court use: every time correct, its basis stated).

Data model (artifact ``data`` / item ``meta``; the UTC epoch stays in artifacts.ts / items.doc_time):

  ts_raw            the source value exactly as recorded ("31/03/2024, 01:30", "2024:03:31 01:30:00")
  ts_local          normalised wall-clock reading of it, no zone ("2024-03-31T01:30:00"), when it is local time
  time_basis        'utc'            source states UTC or an offset (epoch values, "Z", "+05:30")
                    'local_unknown'  local wall-clock time, zone unknown (epoch computed as if it were UTC)
                    'local_assumed'  zone applied from the evidence setting chosen by the examiner
                    'local_detected' zone detected (EXIF OffsetTime, registry TimeZoneInformation, phone settings)
  time_zone         zone applied ("Asia/Kolkata", "UTC+05:30") for local_assumed / local_detected
  time_zone_source  'record' (offset in the record itself, never changed) | 'evidence' (evidence setting)
  time_note         DST caveat: ambiguous / non-existent wall-clock time

Items carry the same keys for ``doc_time`` with the prefix ``doc_time_`` for raw/local
(``doc_time_raw``, ``doc_time_local``) and ``time_basis`` / ``time_zone`` / ``time_zone_source``.

Zone data: Python ``zoneinfo`` with the ``tzdata`` package (Apache-2.0) where the OS has no zone database
(Windows). Windows registry zone names are mapped with the bundled CLDR windowsZones table
(analyser/core/windows_zones.py, Unicode License V3).
"""
from __future__ import annotations

import datetime as _dt
import re
from functools import lru_cache
from typing import Optional

from .windows_zones import CLDR_SOURCE, WINDOWS_TO_IANA

UTC = "utc"
LOCAL_UNKNOWN = "local_unknown"
LOCAL_ASSUMED = "local_assumed"
LOCAL_DETECTED = "local_detected"
BASES = (UTC, LOCAL_UNKNOWN, LOCAL_ASSUMED, LOCAL_DETECTED)
LOCAL_BASES = (LOCAL_UNKNOWN, LOCAL_ASSUMED, LOCAL_DETECTED)
SOURCES = ("examiner", "registry", "detected")

BASIS_TEXT = {
    UTC: "UTC (the source states UTC or an explicit offset)",
    LOCAL_UNKNOWN: "device local time, time zone unknown (shown as if UTC)",
    LOCAL_ASSUMED: "device local time, converted with the time zone set for the evidence by the examiner",
    LOCAL_DETECTED: "device local time, converted with a time zone detected in the evidence",
}

# CLDR still uses some backward-compatible IANA links; present the current canonical names.
_CANONICAL = {
    "Asia/Calcutta": "Asia/Kolkata", "Asia/Katmandu": "Asia/Kathmandu", "Asia/Rangoon": "Asia/Yangon",
    "Asia/Saigon": "Asia/Ho_Chi_Minh", "Europe/Kiev": "Europe/Kyiv", "America/Godthab": "America/Nuuk",
    "America/Indianapolis": "America/Indiana/Indianapolis", "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
    "Pacific/Enderbury": "Pacific/Kanton", "Atlantic/Faeroe": "Atlantic/Faroe", "Asia/Ulan_Bator": "Asia/Ulaanbaatar",
    "Etc/GMT": "UTC", "Etc/UTC": "UTC", "GMT": "UTC", "Etc/Universal": "UTC", "Etc/Zulu": "UTC",
}

_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$", re.I)


def canonical(name: str) -> str:
    return _CANONICAL.get(name, name)


def windows_to_iana(name: Optional[str]) -> Optional[str]:
    """'India Standard Time' -> 'Asia/Kolkata' (CLDR windowsZones, territory 001)."""
    if not name:
        return None
    n = str(name).strip()
    v = WINDOWS_TO_IANA.get(n)
    if v is None:   # case-insensitive fallback (registry values are sometimes re-cased by tools)
        low = n.lower()
        v = next((z for k, z in WINDOWS_TO_IANA.items() if k.lower() == low), None)
    return canonical(v) if v else None


def mapping_source() -> str:
    return CLDR_SOURCE


def fixed_offset_label(minutes: int) -> str:
    s = "+" if minutes >= 0 else "-"
    m = abs(int(minutes))
    return f"UTC{s}{m // 60:02d}:{m % 60:02d}"


def parse_offset(s: Optional[str]) -> Optional[int]:
    """'+05:30' / '-0400' / 'UTC+5:30' -> minutes east of UTC; None if not an offset."""
    if s is None:
        return None
    m = _OFFSET_RE.match(str(s).strip())
    if not m:
        return None
    h, mi = int(m.group(2)), int(m.group(3) or 0)
    if h > 14 or mi > 59:
        return None
    return (h * 60 + mi) * (-1 if m.group(1) == "-" else 1)


def normalise_zone(name: Optional[str]) -> Optional[str]:
    """IANA name, Windows zone name or fixed offset -> canonical stored name; None if unknown."""
    if not name or not str(name).strip():
        return None
    n = str(name).strip()
    if n.upper() in ("UTC", "Z", "GMT", "ETC/UTC", "ETC/GMT"):
        return "UTC"
    off = parse_offset(n)
    if off is not None:
        return "UTC" if off == 0 else fixed_offset_label(off)
    w = windows_to_iana(n)
    if w:
        return w
    if zone(n) is not None:
        return canonical(n)
    return None


@lru_cache(maxsize=512)
def zone(name: Optional[str]) -> Optional[_dt.tzinfo]:
    """tzinfo for a stored zone name (IANA or 'UTC+05:30'); None if unknown / no zone database."""
    if not name:
        return None
    n = str(name).strip()
    if n.upper() == "UTC":
        return _dt.timezone.utc
    off = parse_offset(n)
    if off is not None:
        return _dt.timezone(_dt.timedelta(minutes=off))
    if ".." in n or n.startswith(("/", "\\")):
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(n)
    except Exception:  # noqa: BLE001 - unknown zone / no tz database (install 'tzdata')
        return None


def tz_database() -> dict:
    try:
        import tzdata  # noqa: F401
        ver = getattr(tzdata, "IANA_VERSION", None) or getattr(tzdata, "__version__", None)
        return {"source": "tzdata package", "version": ver}
    except Exception:  # noqa: BLE001
        return {"source": "operating system", "version": None}


# --------------------------------------------------------------------------- conversion
def local_iso(d: _dt.datetime) -> str:
    return d.replace(tzinfo=None, microsecond=0).isoformat()


def parse_local(s: Optional[str]) -> Optional[_dt.datetime]:
    if not s:
        return None
    try:
        d = _dt.datetime.fromisoformat(str(s))
    except ValueError:
        return None
    return d.replace(tzinfo=None)


def local_to_epoch(local: _dt.datetime, zone_name: Optional[str]) -> tuple[Optional[float], Optional[str]]:
    """Wall-clock time in ``zone_name`` -> (UTC epoch, note). No zone -> read as UTC (local_unknown).

    DST: an ambiguous time (clocks go back) is read as the EARLIER occurrence (fold=0); a time that does not
    exist (clocks go forward) is read with the offset in force before the change. Both are stated in the note.
    """
    if local is None:
        return None, None
    local = local.replace(tzinfo=None)
    tz = zone(zone_name) if zone_name else _dt.timezone.utc
    if tz is None:
        return None, f"time zone '{zone_name}' unavailable"
    a = local.replace(tzinfo=tz, fold=0)
    b = local.replace(tzinfo=tz, fold=1)
    note = None
    oa, ob = a.utcoffset(), b.utcoffset()
    if oa != ob:
        back = a.astimezone(_dt.timezone.utc).astimezone(tz).replace(tzinfo=None)
        if back == local:
            note = (f"ambiguous local time (clocks went back in {zone_name}); the earlier occurrence "
                    f"({_off(oa)}) is used, the later would be {_off(ob)}")
        else:
            note = (f"local time does not exist in {zone_name} (clocks went forward); read with the offset "
                    f"before the change ({_off(oa)})")
    try:
        return a.timestamp(), note
    except (OverflowError, OSError, ValueError):
        return None, None


def _off(td) -> str:
    return fixed_offset_label(int((td or _dt.timedelta(0)).total_seconds() // 60))


def stamp(raw, local: Optional[_dt.datetime], basis: str, zone_name: Optional[str] = None,
          zone_source: Optional[str] = None, note: Optional[str] = None) -> dict:
    """Time-basis keys for an artifact's data (see module docstring)."""
    d = {"ts_raw": None if raw is None else str(raw), "time_basis": basis}
    if local is not None:
        d["ts_local"] = local_iso(local)
    if zone_name:
        d["time_zone"] = zone_name
    if zone_source:
        d["time_zone_source"] = zone_source
    if note:
        d["time_note"] = note
    return d


def item_stamp(raw, local: Optional[_dt.datetime], basis: str, zone_name: Optional[str] = None,
               zone_source: Optional[str] = None, note: Optional[str] = None) -> dict:
    """Same keys for an item's meta (doc_time)."""
    s = stamp(raw, local, basis, zone_name, zone_source, note)
    out = {"doc_time_raw": s.pop("ts_raw")}
    if "ts_local" in s:
        out["doc_time_local"] = s.pop("ts_local")
    out.update(s)
    return out


def basis_for_source(source: Optional[str]) -> str:
    """Basis of a time converted with the evidence setting: examiner choice = assumed, else detected."""
    return LOCAL_ASSUMED if (source or "examiner") == "examiner" else LOCAL_DETECTED


def describe(basis: Optional[str], zone_name: Optional[str] = None) -> str:
    if not basis:
        return ""
    t = BASIS_TEXT.get(basis, str(basis))
    if zone_name and basis in (LOCAL_ASSUMED, LOCAL_DETECTED):
        t += f" ({zone_name})"
    return t


def short_label(basis: Optional[str], zone_name: Optional[str] = None) -> str:
    """Compact label for UI / report body: 'local, zone unknown', 'local (Asia/Kolkata, assumed)'."""
    if basis == LOCAL_UNKNOWN:
        return "local, zone unknown"
    if basis == LOCAL_ASSUMED:
        return f"local ({zone_name}, assumed)" if zone_name else "local (assumed zone)"
    if basis == LOCAL_DETECTED:
        return f"local ({zone_name}, detected)" if zone_name else "local (detected zone)"
    return "UTC" if basis == UTC else ""


def zones_for_offsets(samples: list[tuple[float, int]], limit: int = 8) -> list[str]:
    """IANA zones whose UTC offset matches every (utc_epoch, offset_minutes) sample (EXIF OffsetTime evidence)."""
    if not samples:
        return []
    try:
        from zoneinfo import available_timezones
        names = sorted(available_timezones())
    except Exception:  # noqa: BLE001
        return []
    pref = set(WINDOWS_TO_IANA.values())
    out = []
    for n in names:
        if n.startswith(("Etc/", "SystemV/", "posix/", "right/")) or "/" not in n:
            continue
        tz = zone(n)
        if tz is None:
            continue
        ok = True
        for ts, off in samples:
            try:
                o = _dt.datetime.fromtimestamp(ts, tz).utcoffset()
            except (OverflowError, OSError, ValueError):
                ok = False
                break
            if o is None or int(o.total_seconds() // 60) != off:
                ok = False
                break
        if ok:
            out.append(canonical(n))
    out = list(dict.fromkeys(out))
    out.sort(key=lambda z: (0 if z in pref or any(canonical(p) == z for p in pref) else 1, z))
    return out[:limit]
