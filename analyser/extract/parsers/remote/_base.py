"""Shared helpers for the remote-access parsers (analyser/extract/parsers/remote).

Artifact contract (see docs/validation/remote-access-parsers.md):

* ``remote.session``        one remote-control session (incoming / outgoing / unknown)
* ``remote.file_transfer``  one file (or, where the tool only logs a folder, one folder batch) sent / received
* ``remote.tool``           presence / installation / configuration facts of a remote tool

Locators are ``remote:<app>:<file>:<line or row>``. Fields the source does not record are left ABSENT (never
guessed). Times: ``time_basis`` is ``utc`` (the log records UTC or an explicit offset we converted), ``local:<tz>``
or ``local:unknown`` (wall-clock time of the machine; conversion is left to the correlation feature, which knows the
system time zone). ``start_ts`` / ``end_ts`` / ``ts`` are ISO strings: ``...Z`` when UTC, naive when local.
The artifact's own ``ts`` (epoch, used by timelines) is only set when the time basis is UTC.
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Optional

from .. import art as _art

TS_MIN, TS_MAX = 315532800.0, 4102444800.0

APP_SLUG = {
    "AnyDesk": "anydesk", "TeamViewer": "teamviewer", "UltraViewer": "ultraviewer", "RustDesk": "rustdesk",
    "HopToDesk": "hoptodesk", "Splashtop": "splashtop", "ScreenConnect": "screenconnect", "AnyViewer": "anyviewer",
    "Ammyy Admin": "ammyy", "AeroAdmin": "aeroadmin", "Supremo": "supremo", "Radmin": "radmin",
    "RealVNC": "realvnc", "TightVNC": "tightvnc", "UltraVNC": "ultravnc", "TigerVNC": "tigervnc",
    "Chrome Remote Desktop": "chromerd", "Zoho Assist": "zohoassist", "LogMeIn": "logmein",
    "Quick Assist": "quickassist", "AirDroid": "airdroid", "Remote Desktop": "rdp",
}


def slug(app: str) -> str:
    return APP_SLUG.get(app) or re.sub(r"[^a-z0-9]+", "", (app or "remote").lower()) or "remote"


def clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def rart(type_: str, ts: Optional[float], title: str, data: dict, app: str, file: str, where) -> dict:
    ts = ts if ts is not None and TS_MIN <= ts <= TS_MAX else None
    return _art(type_, ts, title, clean(data), f"remote:{slug(app)}:{file}:{where}")


# ------------------------------------------------------------------ platform / user from the evidence path
def platform_of(path: str, default: str = "windows") -> str:
    p = (path or "").replace("\\", "/").lower()
    if re.search(r"(^|/)users/[^/]+/library/|^/library/|/private/var/|/applications/[^/]+\.app/", p):
        return "macos"
    if re.search(r"(^|/)(home/[^/]+|root)/\.(local|config)/|^/var/log/|^/etc/|^/opt/|/\.anydesk/|^/home/", p):
        return "linux"
    if re.search(r"appdata/|programdata/|program files|^[a-z]:/|/windows/|/users/[^/]+/(documents|desktop)", p):
        return "windows"
    return default


def user_of(path: str) -> Optional[str]:
    m = re.search(r"/(?:Users|home|Documents and Settings)/([^/]+)/", (path or "").replace("\\", "/"), re.I)
    return m.group(1) if m and m.group(1).lower() not in ("public", "default", "all users", "shared") else None


# ------------------------------------------------------------------ times
class T:
    """One recorded time: the text as written, a naive datetime, its basis and (UTC basis only) epoch seconds."""
    __slots__ = ("recorded", "dt", "basis", "epoch")

    def __init__(self, recorded: str, dt: _dt.datetime, basis: str, epoch: Optional[float]):
        self.recorded, self.dt, self.basis, self.epoch = recorded, dt, basis, epoch

    @property
    def iso(self) -> str:
        s = self.dt.strftime("%Y-%m-%dT%H:%M:%S")
        return s + "Z" if self.basis == "utc" else s


def mk_time(recorded: str, fmt: str, basis: str, tz: Optional[str] = None) -> Optional[T]:
    """Parse ``recorded`` with ``fmt``. ``tz`` (+05:30 / -0700 / Z) converts to UTC and makes the basis 'utc'."""
    s = recorded.strip()
    try:
        d = _dt.datetime.strptime(s, fmt)
    except ValueError:
        return None
    if not (1980 <= d.year <= 2100):
        return None
    if tz:
        z = tz.strip()
        if z in ("Z", "UTC", "GMT"):
            off = 0
        else:
            m = re.fullmatch(r"([+-])(\d\d):?(\d\d)", z)
            if not m:
                return None
            off = (int(m.group(2)) * 60 + int(m.group(3))) * (1 if m.group(1) == "+" else -1)
        d = d - _dt.timedelta(minutes=off)
        basis = "utc"
    epoch = d.replace(tzinfo=_dt.timezone.utc).timestamp() if basis == "utc" else None
    return T(recorded.strip() + (" " + tz.strip() if tz else ""), d, basis, epoch)


# common timestamp shapes found at the start of vendor logs (group 't' = time, 'tz' = optional offset)
GENERIC_TS = [
    (re.compile(r"^\W{0,3}(?P<t>\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d)(?:[.,]\d+)?\s?(?P<tz>Z|[+-]\d\d:?\d\d)?\b"),
     "%Y-%m-%d %H:%M:%S"),
    (re.compile(r"^\W{0,3}(?P<t>\d{4}/\d\d/\d\d \d\d:\d\d:\d\d)"), "%Y/%m/%d %H:%M:%S"),
    (re.compile(r"^\W{0,3}(?P<t>\d{4}\.\d\d\.\d\d \d\d:\d\d:\d\d)"), "%Y.%m.%d %H:%M:%S"),
    (re.compile(r"^\W{0,3}(?P<t>\d{8}-\d\d:\d\d:\d\d)"), "%Y%m%d-%H:%M:%S"),
    (re.compile(r"^\W{0,3}(?P<t>\d\d-\d\d-\d{4} \d\d:\d\d:\d\d)"), "%d-%m-%Y %H:%M:%S"),
    (re.compile(r"^\W{0,3}(?P<t>\d\d/\d\d/\d{4} \d\d:\d\d:\d\d)"), "%d/%m/%Y %H:%M:%S"),
    (re.compile(r"^\W{0,3}(?P<t>\d\d\.\d\d\.\d{4} \d\d:\d\d:\d\d)"), "%d.%m.%Y %H:%M:%S"),
    (re.compile(r"^\W{0,3}(?P<t>\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d\d:\d\d ?[AP]M)", re.I), "%m/%d/%Y %I:%M:%S %p"),
]


def generic_time(line: str, basis: str = "local:unknown", day_first: bool = True) -> tuple[Optional[T], int]:
    """Leading timestamp of a log line -> (T, end offset). Day/month order: day-first (Indian / European default)
    for dd/mm/yyyy; an impossible day-first value falls back to month-first."""
    for rx, fmt in GENERIC_TS:
        m = rx.match(line)
        if not m:
            continue
        t = m.group("t").replace("T", " ")
        tz = m.groupdict().get("tz")
        r = mk_time(t, fmt, basis, tz)
        if r is None and fmt == "%d/%m/%Y %H:%M:%S":
            r = mk_time(t, "%m/%d/%Y %H:%M:%S", basis, tz)
            if r is not None:
                r.recorded += " (month-first)"
        if r is not None and fmt in ("%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d.%m.%Y %H:%M:%S") and \
                "month-first" not in r.recorded and r.dt.day <= 12 and r.dt.day != r.dt.month:
            r.recorded += " (ambiguous date: day-first assumed)"
        if r is not None:
            return r, m.end()
    return None, 0


def duration(a: Optional[T], b: Optional[T]) -> Optional[int]:
    if a is None or b is None or a.basis != b.basis:
        return None
    s = (b.dt - a.dt).total_seconds()
    return int(s) if 0 <= s < 30 * 86400 else None


# ------------------------------------------------------------------ paths
_WINPATH = re.compile(r"(?:[A-Za-z]:\\|\\\\[^\\\s]+\\)[^\r\n\t\"'<>|*?]+")
_POSIX = re.compile(r"(?<![\w:/])/(?:[^/\0\"'\r\n\t]+/)*[^/\0\"'\r\n\t]+")
_QUOTED = re.compile(r"[\"'\u2018\u2019\u201c\u201d]((?:[A-Za-z]:[\\/]|\\\\|/|~/)[^\"'\u2018\u2019\u201c\u201d\r\n]+)"
                     r"[\"'\u2018\u2019\u201c\u201d]")


def find_paths(msg: str) -> list[str]:
    """Absolute file paths in a log message: quoted paths first, then bare Windows / POSIX paths."""
    out = [m.group(1).strip() for m in _QUOTED.finditer(msg)]
    if out:
        return out
    out = [m.group(0).rstrip(" .,;)]") for m in _WINPATH.finditer(msg)]
    if out:
        return out
    return [m.group(0).rstrip(" .,;)]") for m in _POSIX.finditer(msg) if m.group(0).count("/") >= 2]


def base_name(path: str) -> str:
    return re.split(r"[\\/]", (path or "").rstrip("\\/"))[-1]


def looks_like_file(path: str) -> bool:
    b = base_name(path)
    return bool(b) and bool(re.search(r"\.[A-Za-z0-9]{1,8}$", b))


IP_RX = re.compile(r"\b((?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3})\b")


def session_key(app: str, rid: Optional[str], start: Optional[T]) -> str:
    return f"{app}|{rid or '?'}|{start.iso if start else '?'}"
