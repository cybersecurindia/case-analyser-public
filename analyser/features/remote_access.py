r"""Remote access & file transfers (docs/validation/remote-access.md).

Builds, from the ``remote.session`` / ``remote.file_transfer`` / ``remote.tool`` artifacts written by the parsers
(analyser/extract/parsers/remote/*, parsers/windows/remote_access.py, parsers/mobile/{android,ios}/remote_apps.py),
a DERIVED view of who connected to a device, when, and which files moved — and ties every transferred file to the
case with named, confidence-rated rules. Nothing in the evidence or in the artifacts is changed.

Steps (run at ingest finalise and on demand; idempotent; parameters + rule-set version recorded in ra_runs):
  1. Time normalisation. Each record keeps its raw value and the parser's basis ('utc' | 'local:<tz>' |
     'local:unknown'). Local times are converted to UTC with, in order: a zone stated by the record itself; the
     evidence time zone set by the examiner (analyser/features/timezones.py); the Windows registry
     TimeZoneInformation / phone settings (persist.sys.timezone) suggestion for that evidence; a ``device_tz`` field
     recorded by a parser. The basis is stated in words ("derived from ..."). With no zone, the UTC time is left
     empty (the wall-clock reading is shown as "local, zone unknown") and time-window rules are not applied.
  2. Grouping. Records of one session seen in several logs (same evidence + app + remote ID, or remote IP when no ID
     is logged, + start within the tolerance) are grouped into one session that lists every source record; the
     same for transfers (same app + file name + direction, time within tolerance, size equal or unknown). Each
     transfer is linked to its session by session key, else by time window.
  3. Correlation of every transfer with the case (each link = one rule; nothing merged):
       full_path        same full path (drive / volume / image prefix ignored, case-insensitive)          high
       name_size        same file name and byte size (any evidence; other evidence stated)                 high
       name_in_folder   same name in the destination folder, size not recorded                            medium
       name_only        same name elsewhere on that evidence                                              low
       usn_create       USN journal create / rename of that name within +-window of the transfer          high
       usn_mft_reference  the file the USN record refers to (same MFT entry + sequence)                    high
       logfile_name     $LogFile record of that name within +-window                                      medium
       mft_created      $FILE_NAME / created time of a same-name file within +-window                     medium
       opened_after     shortcut / Jump List / recent-document of that name after the transfer            medium
       executed_after   Prefetch / Amcache / BAM / UserAssist / ShimCache of that name after the transfer  high for
                        executables, else medium
       same_sha256      other copies with the SHA-256 of a matched file                                   high
       tsclient_copy    local file with the name of a file reached through \\tsclient\ (RDP)              medium
     A transfer with no high / medium match to a live file is flagged: found_deleted (only a deleted / metadata
     carved entry matches - its overwrite status is shown), trace_only (journal / shortcut traces, no file), or
     not_found ("not found - possibly deleted, moved or not acquired").
  4. Fraud indicators (INVESTIGATIVE LEADS, never findings): incoming session followed within N minutes by a debit
     transaction (bank / UPI SMS, payment app), an OTP SMS, a bank SMS or a new app install on the same evidence;
     remote app installed shortly before its first session; accessibility / screen-capture permission granted to
     a remote app; unattended access enabled; the same remote ID / IP on several devices of the case or in other
     cases of the workstation intelligence index.

Routes (GET work on read-only cases; without stored results the view is computed live and not stored):
  GET  /api/cases/{c}/remote-access/status
  GET  /api/cases/{c}/remote-access/summary          ?evidence_id=
  GET  /api/cases/{c}/remote-access/sessions         ?evidence_id=&app=&direction=&q=
  GET  /api/cases/{c}/remote-access/sessions/{id}
  GET  /api/cases/{c}/remote-access/transfers        ?evidence_id=&app=&direction=&found=&confidence=&inferred=&q=
  GET  /api/cases/{c}/remote-access/transfers/{id}   transfer + matches + source records + session
  GET  /api/cases/{c}/remote-access/leads            ?evidence_id=&kind=
  GET  /api/cases/{c}/remote-access/tools            ?evidence_id=
  GET  /api/cases/{c}/remote-access/raw              ?item_id=&line=&context=  raw log lines around a line
  POST /api/cases/{c}/remote-access/rebuild          {fraud_window_min, window_s, ...} ?wait=1  (audited)
Excel: analyser/features/xlsx_export.py kind ``remote_access``. Report annex "Remote access and file transfers":
report_render include option ``remote_access``.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sqlite3
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.util import chunks, iso, qmarks

router = APIRouter()

VERSION = "1.0"
TYPES = ("remote.session", "remote.file_transfer", "remote.tool")
DEFAULTS = {"window_s": 60,                 # USN / $LogFile / MFT created-time window around a transfer (+-)
            "session_tolerance_s": 120,     # grouping of one session seen in several logs
            "transfer_tolerance_s": 10,     # grouping of one transfer seen in several logs
            "after_days": 30,               # opened / executed after the transfer: within this many days
            "fraud_window_min": 60,         # incoming session followed within N minutes by ...
            "install_window_h": 24}         # remote app installed at most N hours before its first session
LIMITS = {"window_s": (5, 3600), "session_tolerance_s": (0, 3600), "transfer_tolerance_s": (0, 600),
          "after_days": (1, 3650), "fraud_window_min": (1, 1440), "install_window_h": (1, 24 * 90)}
LEAD_NOTE = ("Investigative lead (derived by a timing / configuration heuristic): it points to records worth "
             "reviewing. It is not evidence of fraud and does not show who operated the device.")
INFERRED_NOTE = ("Inferred: no log of the remote tool records this transfer; it is inferred from indirect traces "
                 "(e.g. a \\\\tsclient\\ path reached through RDP drive redirection).")
NOT_FOUND = "not found \u2014 possibly deleted, moved or not acquired"
CONF_ORDER = {"high": 3, "medium": 2, "low": 1}
RULES = {
    "full_path": ("Same full path (drive / volume / image prefix ignored, case-insensitive)", "high"),
    "name_size": ("Same file name and byte size", "high"),
    "name_in_folder": ("Same file name in the destination folder (size not recorded)", "medium"),
    "name_only": ("Same file name elsewhere on this evidence", "low"),
    "usn_create": ("USN journal: file of that name created / renamed within the window", "high"),
    "usn_mft_reference": ("File the USN record refers to (same MFT entry and sequence)", "high"),
    "logfile_name": ("$LogFile record of that name within the window", "medium"),
    "mft_created": ("Created time ($FILE_NAME / file system) of a same-name file within the window", "medium"),
    "opened_after": ("Opened after the transfer (shortcut / Jump List / recent document)", "medium"),
    "executed_after": ("Executed after the transfer (Prefetch / Amcache / BAM / UserAssist / ShimCache)", "high"),
    "same_sha256": ("Another copy with the SHA-256 of a matched file", "high"),
    "tsclient_copy": ("Local file with the name of a file reached through \\\\tsclient\\ (RDP drive redirection)",
                      "medium"),
}
LEAD_KINDS = {
    "debit_after_session": "Debit transaction after an incoming remote session",
    "otp_after_session": "OTP / verification SMS after an incoming remote session",
    "bank_sms_after_session": "Bank / UPI SMS after an incoming remote session",
    "app_installed_after_session": "App installed after an incoming remote session",
    "installed_before_first_session": "Remote app installed shortly before its first session",
    "accessibility_permission": "Accessibility permission granted to a remote app",
    "screen_capture_permission": "Screen-capture permission granted to a remote app",
    "unattended_access": "Unattended access enabled",
    "same_remote_id_across_devices": "Same remote ID on several devices of this case",
    "same_remote_ip_across_devices": "Same remote IP on several devices of this case",
    "remote_id_in_other_case": "Remote ID / IP also seen in another case",
}
EXEC_EXT = {"exe", "msi", "bat", "cmd", "ps1", "scr", "dll", "com", "vbs", "js", "jar", "apk", "hta", "lnk", "msix",
            "appx", "sh", "py", "pif", "cpl"}

# Known remote tools: canonical label, Android / iOS package ids and Windows executable names (lower case). Used to
# name apps consistently and to find install times of the app (phone.app / win.program.installed).
KNOWN = {
    "anydesk": ("AnyDesk", ("com.anydesk.anydeskandroid", "com.anydesk.adcontrol.ad1", "com.philandro.anydesk"),
                ("anydesk.exe",)),
    "teamviewer": ("TeamViewer", ("com.teamviewer.teamviewer.market.mobile", "com.teamviewer.quicksupport.market",
                                  "com.teamviewer.host.market", "com.teamviewer.quicksupport.addon.universal",
                                  "com.teamviewer.teamviewer"), ("teamviewer.exe", "teamviewer_service.exe",
                                                                  "tv_w32.exe", "tv_x64.exe")),
    "ultraviewer": ("UltraViewer", (), ("ultraviewer_desktop.exe", "ultraviewer_service.exe", "ultraviewer.exe")),
    "rustdesk": ("RustDesk", ("com.carriez.flutter_hbb",), ("rustdesk.exe",)),
    "airdroid": ("AirDroid", ("com.sand.airdroid", "com.sand.airdroidbiz", "com.sand.airmirror",
                              "com.sand.airdroidkidp"), ("airdroid.exe",)),
    "chromeremotedesktop": ("Chrome Remote Desktop", ("com.google.chromeremotedesktop",),
                            ("remoting_host.exe", "remoting_desktop.exe")),
    "rdp": ("Remote Desktop (RDP)", ("com.microsoft.rdc.androidx", "com.microsoft.rdc.android"),
            ("mstsc.exe", "msrdc.exe")),
    "splashtop": ("Splashtop", ("com.splashtop.remote.pad.v2", "com.splashtop.sos", "com.splashtop.streamer.csrs"),
                  ("srserver.exe", "strwinclt.exe", "sragent.exe")),
    "supremo": ("Supremo", (), ("supremo.exe", "supremoservice.exe")),
    "ammyyadmin": ("Ammyy Admin", (), ("aa_v3.exe", "ammyy_admin.exe")),
    "aeroadmin": ("AeroAdmin", (), ("aeroadmin.exe",)),
    "anyviewer": ("AnyViewer", ("com.aomei.anyviewer",), ("anyviewer.exe", "rcservice.exe")),
    "todesk": ("ToDesk", ("youqu.android.todesk",), ("todesk.exe", "todesk_service.exe")),
    "sunlogin": ("Sunlogin", ("com.oray.sunlogin",), ("sunloginclient.exe",)),
    "quickassist": ("Quick Assist", (), ("quickassist.exe",)),
    "screenconnect": ("ScreenConnect", (), ("screenconnect.clientservice.exe", "screenconnect.windowsclient.exe")),
    "logmein": ("LogMeIn", (), ("logmein.exe", "lmiguardiansvc.exe")),
    "zohoassist": ("Zoho Assist", ("com.zoho.assist.agent", "com.zoho.assist"), ("zohoassist.exe", "za_connect.exe")),
    "vnc": ("VNC", ("com.realvnc.viewer.android",), ("vncviewer.exe", "vncserver.exe", "tvnserver.exe", "winvnc.exe")),
}
_ALIASES = {"remotedesktop": "rdp", "mstsc": "rdp", "remotedesktopprotocol": "rdp", "microsoftremotedesktop": "rdp",
            "terminalservices": "rdp", "ammyy": "ammyyadmin", "teamviewerqs": "teamviewer",
            "teamviewerquicksupport": "teamviewer", "airdroidbusiness": "airdroid", "airmirror": "airdroid",
            "connectwisecontrol": "screenconnect", "realvnc": "vnc", "tightvnc": "vnc", "ultravnc": "vnc",
            "crd": "chromeremotedesktop", "remotingdesktop": "chromeremotedesktop"}

_OTP = re.compile(r"\b(?:OTP|one[\s-]?time[\s-]?(?:password|passcode|pin)|verification code|security code)\b", re.I)
_BANK_SMS = re.compile(r"\b(debited|spent|withdrawn|sent|paid|transferred|deducted)\b", re.I)
_AMOUNT = re.compile(r"(?:Rs\.?|INR|\u20b9)\s*\d", re.I)
_TSCLIENT = re.compile(r"\\\\tsclient\\", re.I)
_TZ_SUFFIX = re.compile(r"(Z|[+-]\d\d:?\d\d)$")


# ============================================================================================ small helpers
def _d(s) -> dict:
    try:
        v = json.loads(s) if isinstance(s, str) else s
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def app_key(app) -> str:
    k = re.sub(r"[^a-z0-9]", "", str(app or "").lower())
    k = _ALIASES.get(k, k)
    if k in KNOWN:
        return k
    for kk in KNOWN:
        if k.startswith(kk):
            return kk
    return k or "unknown"


def app_label(app) -> str:
    k = app_key(app)
    return KNOWN[k][0] if k in KNOWN else (str(app).strip() or "Unknown")


def norm_rid(v) -> str | None:
    if v in (None, ""):
        return None
    s = re.sub(r"[\s-]", "", str(v)).lower()
    return s or None


def basename(p) -> str | None:
    if not isinstance(p, str) or not p.strip():
        return None
    b = re.split(r"[\\/]", p.strip().rstrip("\\/"))[-1]
    return b.lower() if b and b not in (".", "..") else None


_ANDROID_ROOTS = (("/storage/emulated/0/", "/sdcard/"), ("/storage/self/primary/", "/sdcard/"),
                  ("/data/media/0/", "/sdcard/"), ("/mnt/sdcard/", "/sdcard/"), ("/sdcard/", "/sdcard/"))


def norm_path(p) -> str | None:
    """'/users/x/downloads/a.pdf' from 'C:\\Users\\x\\Downloads\\a.pdf', 'ev1:/vol/Users/...', \\\\tsclient\\C\\...;
    Android storage roots unified to /sdcard/. None for a bare name."""
    if not isinstance(p, str) or not p.strip():
        return None
    s = p.strip().replace("\\", "/").lower()
    s = re.sub(r"^ev\d+:", "", s)
    s = s.split("!/")[-1]
    if s.startswith("//?/") or s.startswith("//./"):
        s = s[4:]
    if s.startswith("//tsclient/"):
        s = "/" + s[len("//tsclient/"):]
        s = re.sub(r"^/([a-z])/", r"/", s)
    s = re.sub(r"^/?[a-z]:(?=/|$)", "", s)
    if not s.startswith("/"):
        if "/" not in s:
            return None
        s = "/" + s
    s = "/" + "/".join(x for x in s.split("/") if x and x != ".")
    s2 = s + "/"
    for a, b in _ANDROID_ROOTS:
        i = s2.find(a)
        if i >= 0:
            s = (b + s2[i + len(a):]).rstrip("/")
            break
    return s if s != "/" else None


def path_matches(item_path: str | None, target: str | None) -> bool:
    """Item path (fs_path / vpath, normalised) equals the target path or ends with it (target >= 2 segments)."""
    a, b = norm_path(item_path), norm_path(target)
    if not a or not b:
        return False
    if a == b:
        return True
    return b.count("/") >= 2 and a.endswith(b)


def folder_of(p) -> str | None:
    n = norm_path(p)
    if not n or n.count("/") < 2:
        return None
    return n.rsplit("/", 1)[0]


def _int(v) -> int | None:
    try:
        n = int(float(v))
        return n if n >= 0 else None
    except (TypeError, ValueError):
        return None


def _line_of(locator: str | None, d: dict) -> int | None:
    for k in ("line", "line_no", "row"):
        if _int(d.get(k)) is not None:
            return _int(d.get(k))
    m = re.search(r":(\d+)$", locator or "")
    return int(m.group(1)) if m else None


def _ext(name: str | None) -> str:
    n = (name or "").lower()
    return n.rsplit(".", 1)[-1] if "." in n else ""


def intel_identifiers(d: dict, include_ip: bool = False) -> list[tuple[str, str, str]]:
    """(type, normalised value, display) of a remote.session / remote.tool record for the cross-case index
    (analyser/features/intel.py) and watch lists: remote-tool IDs ('remote_id') and, when enabled, public IPs."""
    out = []
    lab = app_label(d.get("app"))
    for k in ("remote_id", "local_id", "alias", "client_id", "device_id"):
        v = d.get(k)
        r = norm_rid(v)
        if r and len(r) >= 6 and not r.startswith("0000"):
            out.append(("remote_id", r, f"{lab} {v}"))
    ip = d.get("remote_ip")
    if include_ip and ip:
        try:
            import ipaddress
            if ipaddress.ip_address(str(ip).strip()).is_global:
                out.append(("ip", str(ip).strip(), str(ip).strip()))
        except ValueError:
            pass
    return out


# ============================================================================================ time
def _epoch_any(v) -> tuple[float | None, _dt.datetime | None, bool]:
    """(epoch read as UTC, naive wall-clock reading, offset_stated) from an epoch number / ISO string."""
    if v is None or v == "":
        return None, None, False
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        x = float(v)
        if x > 1e12:
            x /= 1000.0
        try:
            return x, _dt.datetime.fromtimestamp(x, _dt.timezone.utc).replace(tzinfo=None), False
        except (OverflowError, OSError, ValueError):
            return None, None, False
    s = str(v).strip()
    if re.fullmatch(r"\d{9,13}(?:\.\d+)?", s):
        return _epoch_any(float(s))
    s2 = s.replace("/", "-")
    if len(s2) >= 19 and s2[10] == " ":
        s2 = s2[:10] + "T" + s2[11:]
    s2 = re.sub(r"Z$", "+00:00", s2)
    d = None
    try:
        d = _dt.datetime.fromisoformat(s2)
    except ValueError:
        for fmt in ("%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%Y-%m-%d %H:%M"):
            try:
                d = _dt.datetime.strptime(s2.replace("T", " ")[:19], fmt)
                break
            except ValueError:
                continue
    if d is None:
        return None, None, False
    if d.tzinfo is not None:
        return d.timestamp(), d.replace(tzinfo=None), True
    return d.replace(tzinfo=_dt.timezone.utc).timestamp(), d, False


class Zones:
    """Per-evidence zone for local-time records: examiner setting > registry / phone settings > device_tz field."""

    def __init__(self, con):
        self.con = con
        self.cache: dict = {}
        self.device_tz: dict = {}

    def note_device_tz(self, ev, tz, where):
        if ev is not None and tz and ev not in self.device_tz:
            self.device_tz[ev] = (tz, where)

    def for_evidence(self, ev) -> tuple[str | None, str | None]:
        if ev in self.cache:
            return self.cache[ev]
        from analyser.core import timezones as tzs
        from . import timezones as TZ
        res: tuple[str | None, str | None] = (None, None)
        try:
            s = TZ.get_setting(self.con, ev)
        except sqlite3.Error:
            s = None
        if s and s.get("tz_name"):
            who = {"examiner": "set by the examiner", "registry": "from the Windows registry",
                   "detected": "detected"}.get(s.get("source"), s.get("source") or "")
            res = (s["tz_name"], f"derived from the evidence time zone {s['tz_name']} ({who}"
                                 + (f", {s['set_by']}" if s.get("set_by") else "") + ")")
        else:
            try:
                sug = TZ.suggestions(self.con, ev)
            except Exception:  # noqa: BLE001 - suggestions need tables that may be missing
                sug = []
            for x in sug:
                if x["source"] in ("registry", "detected") and x.get("confidence") == "high":
                    src = ("Windows registry TimeZoneInformation (SYSTEM hive)" if x["source"] == "registry"
                           else "phone settings (persist.sys.timezone / time_zone)")
                    res = (x["tz_name"], f"derived from {src}: {x['tz_name']} \u2014 suggested zone, not yet "
                                         "confirmed by the examiner in Time zones")
                    break
            if res[0] is None and ev in self.device_tz:
                tz, where = self.device_tz[ev]
                z = tzs.normalise_zone(tz)
                if z:
                    res = (z, f"derived from the device time zone {z} recorded in {where}")
        self.cache[ev] = res
        return res

    def to_utc(self, ev, raw, basis: str | None, assumed: bool = False, zone_hint: str | None = None) -> dict:
        """{utc, raw, basis, utc_basis, tz, local} for one recorded time."""
        from analyser.core import timezones as tzs
        epoch, local, stated = _epoch_any(raw)
        b = str(basis or "").strip()
        out = {"utc": None, "raw": None if raw is None else str(raw), "basis": b or None, "utc_basis": None,
               "tz": None, "local": local.isoformat() if local else None}
        if epoch is None:
            out["utc_basis"] = "no time recorded" if raw in (None, "") else "time not readable"
            return out
        if stated:
            out.update(utc=epoch, utc_basis=(
                "UTC as recorded; UTC is ASSUMED by the parser for this log format \u2014 verify against a known event"
                if assumed else "UTC: the record states its offset"))
            return out
        low = b.lower()
        if low in ("utc", "") and not low.startswith("local"):
            if low == "":
                out.update(utc=epoch, utc_basis="read as UTC (the parser stated no time basis)")
            else:
                out.update(utc=epoch, utc_basis="UTC as recorded (parser basis: utc)"
                           + ("; UTC is ASSUMED by the parser for this log format — verify against a known "
                              "event" if assumed else ""))
            return out
        zone = None
        why = None
        if low in ("local_assumed", "local_detected") and zone_hint:
            z = tzs.normalise_zone(zone_hint)
            if z:
                zone, why = z, f"derived from the zone applied to this record ({z}, {low.split('_')[1]})"
        if zone is None and low.startswith("local:") and low not in ("local:unknown", "local:"):
            z = tzs.normalise_zone(b.split(":", 1)[1])
            if z:
                zone, why = z, f"derived from the zone stated for this record ({z})"
        if zone is None:
            zone, why = self.for_evidence(ev)
        if zone is None:
            out["utc_basis"] = "local time, zone unknown \u2014 no UTC derived (set the evidence time zone)"
            return out
        utc, note = tzs.local_to_epoch(local, zone)
        out.update(utc=utc, tz=zone, utc_basis=why + (f"; {note}" if note else ""))
        return out


# ============================================================================================ loading
def _params(p: dict | None) -> dict:
    out = dict(DEFAULTS)
    for k, v in (p or {}).items():
        if k in LIMITS and v not in (None, ""):
            try:
                x = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{k} must be a number")
            lo, hi = LIMITS[k]
            if not lo <= x <= hi:
                raise ValueError(f"{k} must be between {lo} and {hi}")
            out[k] = int(x) if float(x).is_integer() else x
    return out


def _load(con) -> list[dict]:
    rows = con.execute(
        f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, a.locator, i.evidence_id, i.vpath, i.name "
        f"FROM artifacts a JOIN items i ON i.id = a.item_id WHERE a.type IN ({qmarks(len(TYPES))}) ORDER BY a.id",
        TYPES).fetchall()
    out = []
    for aid, iid, typ, ts, title, data, loc, ev, vpath, name in rows:
        d = _d(data)
        out.append({"id": aid, "item_id": iid, "type": typ, "ts": ts, "title": title, "d": d, "locator": loc,
                    "ev": ev, "vpath": vpath, "name": name})
    return out


def _source(a: dict) -> dict:
    d = a["d"]
    return {"artifact_id": a["id"], "item_id": a["item_id"], "log_path": d.get("log_path") or a["vpath"],
            "locator": a["locator"], "line": _line_of(a["locator"], d), "raw_line": d.get("raw_line"),
            "source": d.get("source"), "time_basis": d.get("time_basis"), "app": d.get("app"),
            "evidence_locator": d.get("evidence_locator") or d.get("derived_from")}


def _raw_time(d: dict, key: str, art_ts):
    """The recorded time: the field itself, else the wall-clock reading (ts_local) of a local-time record, else the
    artifact epoch."""
    if d.get(key) not in (None, ""):
        return d[key]
    if str(d.get("time_basis") or "").startswith("local") and d.get("ts_local"):
        return d["ts_local"]
    return art_ts


def _skey(d: dict) -> str | None:
    if d.get("session_key"):
        return str(d["session_key"])
    if d.get("app") and (d.get("remote_id") or d.get("start_ts")):
        return f"{d.get('app')}|{d.get('remote_id') or ''}|{d.get('start_ts') or ''}"
    return None


# ============================================================================================ the analysis
def analyse(con, params: dict | None = None) -> dict:
    """Pure computation (no writes): {sessions, transfers, matches, leads, tools, params, notes}."""
    P = _params(params)
    arts = _load(con)
    zones = Zones(con)
    for a in arts:
        tz = a["d"].get("device_tz") or a["d"].get("time_zone_device")
        if tz:
            zones.note_device_tz(a["ev"], tz, f"{a['type']} record {a['id']}")
    try:
        for ev, data in con.execute("SELECT i.evidence_id, a.data FROM artifacts a JOIN items i ON i.id=a.item_id "
                                    "WHERE a.type='device.info' LIMIT 200"):
            dd = _d(data)
            tz = dd.get("device_tz") or dd.get("timezone") or dd.get("time_zone")
            if tz:
                zones.note_device_tz(ev, tz, "device information (device.info)")
    except sqlite3.Error:
        pass
    sessions = _sessions(arts, zones, P)
    transfers = _transfers(arts, zones, P)
    transfers += _tsclient_traces(con, transfers, zones)
    _link_sessions(sessions, transfers, P)
    matches = _correlate(con, transfers, P)
    tools = _tools(arts, zones)
    leads = _leads(con, sessions, tools, zones, P)
    return {"sessions": sessions, "transfers": transfers, "matches": matches, "leads": leads, "tools": tools,
            "params": P, "version": VERSION, "artifact_count": len(arts)}


def _sessions(arts, zones, P) -> list[dict]:
    raw = []
    for a in arts:
        if a["type"] != "remote.session":
            continue
        d = a["d"]
        st = zones.to_utc(a["ev"], _raw_time(d, "start_ts", a["ts"]), d.get("time_basis"),
                          bool(d.get("time_basis_assumed")), d.get("time_zone"))
        en = zones.to_utc(a["ev"], d.get("end_ts"), d.get("time_basis"), bool(d.get("time_basis_assumed")),
                          d.get("time_zone")) if d.get("end_ts") not in (None, "") else None
        end_utc = en["utc"] if en else None
        dur = d.get("duration_s")
        try:
            dur = float(dur) if dur not in (None, "") else None
        except (TypeError, ValueError):
            dur = None
        if end_utc is None and dur is not None and st["utc"] is not None:
            end_utc = st["utc"] + dur
        if dur is None and end_utc is not None and st["utc"] is not None:
            dur = max(0.0, end_utc - st["utc"])
        raw.append({"evidence_id": a["ev"], "app": app_label(d.get("app")), "app_key": app_key(d.get("app")),
                    "platform": d.get("platform"), "direction": d.get("direction") or "unknown",
                    "local_id": d.get("local_id"), "remote_id": d.get("remote_id"), "remote_name": d.get("remote_name"),
                    "remote_ip": d.get("remote_ip"), "remote_port": _int(d.get("remote_port")), "user": d.get("user"),
                    "session_type": d.get("session_type"), "auth": d.get("auth"), "start_utc": st["utc"],
                    "end_utc": end_utc, "duration_s": dur, "start_raw": st["raw"], "start_local": st["local"],
                    "time_basis": d.get("time_basis"), "utc_basis": st["utc_basis"], "tz_name": st["tz"],
                    "keys": [k for k in [_skey(d)] if k], "sources": [_source(a)], "merge_rule": None,
                    "primary_artifact_id": a["id"], "_rid": norm_rid(d.get("remote_id")),
                    "inferred": bool(d.get("inferred")), "inference_rule": d.get("inference_rule"),
                    "_t": st["utc"] if st["utc"] is not None else (_epoch_any(st["raw"])[0] if st["raw"] else None)})
    raw.sort(key=lambda s: (s["evidence_id"] or 0, s["app_key"], s["_t"] or 0, s["primary_artifact_id"]))
    out: list[dict] = []
    tol = P["session_tolerance_s"]
    for s in raw:
        tgt = None
        for o in reversed(out[-50:]):
            if o["evidence_id"] != s["evidence_id"] or o["app_key"] != s["app_key"]:
                continue
            if o["_t"] is None or s["_t"] is None or abs(o["_t"] - s["_t"]) > tol:
                continue
            if o["direction"] != s["direction"] and "unknown" not in (o["direction"], s["direction"]):
                continue
            if o["_rid"] and s["_rid"]:
                if o["_rid"] != s["_rid"]:
                    continue
                rule = "same app, remote ID and start time within tolerance"
            elif not o["_rid"] and not s["_rid"] and o["remote_ip"] and o["remote_ip"] == s["remote_ip"]:
                rule = "same app, remote IP and start time within tolerance (no remote ID logged)"
            elif (o["_rid"] or s["_rid"]) and (o["remote_ip"] and o["remote_ip"] == s["remote_ip"]):
                rule = "same app, remote IP and start time within tolerance (remote ID in one log only)"
            else:
                continue
            tgt = (o, rule)
            break
        if tgt is None:
            out.append(s)
            continue
        o, rule = tgt
        o["sources"] += s["sources"]
        o["keys"] = sorted(set(o["keys"]) | set(s["keys"]))
        o["merge_rule"] = rule + f" (tolerance {tol} s)"
        for k in ("platform", "local_id", "remote_id", "remote_name", "remote_ip", "remote_port", "user",
                  "session_type", "auth", "end_utc", "duration_s"):
            if o.get(k) in (None, "") and s.get(k) not in (None, ""):
                o[k] = s[k]
        if o["direction"] == "unknown":
            o["direction"] = s["direction"]
        o["_rid"] = o["_rid"] or s["_rid"]
        if (o["start_utc"] is None and s["start_utc"] is not None) or \
                (s["start_utc"] is not None and o["start_utc"] is not None and s["start_utc"] < o["start_utc"]):
            for k in ("start_utc", "start_raw", "start_local", "time_basis", "utc_basis", "tz_name"):
                o[k] = s[k]
    out.sort(key=lambda s: (s["start_utc"] is None, s["start_utc"] or s["_t"] or 0, s["primary_artifact_id"]))
    for n, s in enumerate(out, 1):
        s["id"] = n
    return out


def _transfers(arts, zones, P) -> list[dict]:
    raw = []
    for a in arts:
        if a["type"] != "remote.file_transfer":
            continue
        d = a["d"]
        dirn = d.get("direction") or "unknown"
        src = d.get("src_path") or (d.get("path") if dirn != "to_this_device" else None)
        dst = d.get("dst_path") or (d.get("path") if dirn == "to_this_device" else None)
        name = d.get("file_name") or (basename(dst) if dst and "." in (basename(dst) or "") else None) or \
            (basename(src) if src and "." in (basename(src) or "") else None)
        t = zones.to_utc(a["ev"], _raw_time(d, "ts", a["ts"]), d.get("time_basis"),
                         bool(d.get("time_basis_assumed")), d.get("time_zone"))
        inferred = bool(d.get("inferred")) or bool(_TSCLIENT.search(f"{d.get('src_path') or ''}{d.get('dst_path') or ''}"))
        raw.append({"evidence_id": a["ev"], "artifact_id": a["id"], "app": app_label(d.get("app")),
                    "app_key": app_key(d.get("app")), "platform": d.get("platform"),
                    "direction": dirn, "file_name": name, "src_path": src, "dst_path": dst,
                    "folder": d.get("folder"), "files_count": _int(d.get("files_count")),
                    "size": _int(d.get("size")), "ts_utc": t["utc"], "ts_raw": t["raw"],
                    "ts_local": t["local"], "time_basis": d.get("time_basis"), "utc_basis": t["utc_basis"],
                    "tz_name": t["tz"], "status": d.get("status") or "unknown", "method": d.get("method"),
                    "inferred": inferred, "inference_rule": d.get("inference_rule") or (
                        "\\\\tsclient\\ path (RDP drive redirection)" if inferred and not d.get("inferred") else None),
                    "session_key": d.get("session_key"), "sources": [_source(a)], "notes": [],
                    "_t": t["utc"] if t["utc"] is not None else (_epoch_any(t["raw"])[0] if t["raw"] else None)})
    raw.sort(key=lambda x: (x["evidence_id"] or 0, x["app_key"], (x["file_name"] or "").lower(), x["_t"] or 0,
                            x["artifact_id"]))
    out: list[dict] = []
    tol = P["transfer_tolerance_s"]
    for x in raw:
        o = out[-1] if out else None
        if (o is not None and o["evidence_id"] == x["evidence_id"] and o["app_key"] == x["app_key"]
                and (o["file_name"] or o["folder"] or "").lower() == (x["file_name"] or x["folder"] or "").lower()
                and (o["file_name"] or o["folder"]) and o["direction"] == x["direction"]
                and o["_t"] is not None and x["_t"] is not None and abs(o["_t"] - x["_t"]) <= tol
                and (o["size"] is None or x["size"] is None or o["size"] == x["size"])):
            o["sources"] += x["sources"]
            o["notes"].append(f"Also recorded in {x['sources'][0]['log_path']} (grouped: same app, file name, direction,"
                              f" time within {tol} s, size equal or not recorded)")
            for k in ("src_path", "dst_path", "size", "session_key", "method"):
                if o.get(k) in (None, "") and x.get(k) not in (None, ""):
                    o[k] = x[k]
            if o["status"] in ("unknown", None) and x["status"] not in ("unknown", None):
                o["status"] = x["status"]
            continue
        out.append(x)
    return out


def _tsclient_traces(con, transfers, zones) -> list[dict]:
    """Derived transfers for \\\\tsclient\\ paths in shortcuts / Jump Lists / MRU / ShellBags when no parser record
    covers them (RDP drive redirection: the file was on the RDP client's drive). Inferred, never logged."""
    have = {norm_path(t.get("src_path")) for t in transfers} | {norm_path(t.get("dst_path")) for t in transfers}
    out = []
    try:
        rows = con.execute(
            "SELECT a.id, a.item_id, a.type, a.ts, a.data, a.locator, i.evidence_id, i.vpath FROM artifacts a "
            "JOIN items i ON i.id = a.item_id WHERE a.type IN ('win.lnk','win.jumplist','win.mru','win.shellbag',"
            "'user.recent_item','document.recent') AND instr(lower(a.data), 'tsclient') > 0 LIMIT 5000").fetchall()
    except sqlite3.Error:
        return out
    seen = set()
    for aid, iid, typ, ts, data, loc, ev, vpath in rows:
        d = _d(data)
        path = None
        for k in ("local_path", "target_path", "path", "network_path", "name"):
            v = d.get(k)
            if isinstance(v, str) and _TSCLIENT.search(v.replace("/", "\\")):
                path = v
                break
        if not path:
            m = re.search(r"\\\\\\\\tsclient\\\\[^\"]+", data or "", re.I)
            if m:
                path = json.loads(f'"{m.group(0)}"')
        if not path or typ == "win.shellbag" and "." not in (basename(path) or ""):
            continue
        np_ = norm_path(path)
        if np_ in have or (ev, np_) in seen:
            continue
        seen.add((ev, np_))
        t = zones.to_utc(ev, ts, "utc")
        out.append({"evidence_id": ev, "artifact_id": None, "app": "Remote Desktop (RDP)", "app_key": "rdp",
                    "platform": "windows", "direction": "unknown", "file_name": basename(path) and
                    re.split(r"[\\/]", path.rstrip("\\/"))[-1], "src_path": path, "dst_path": None, "folder": None, "files_count": None, "size":
                    _int(d.get("target_size") or d.get("size")), "ts_utc": t["utc"], "ts_raw": t["raw"],
                    "ts_local": t["local"], "time_basis": "utc", "utc_basis": f"time of the {typ} record "
                    "(file accessed through RDP drive redirection; transfer time not recorded)", "tz_name": None,
                    "status": "unknown", "method": "drive_redirection", "inferred": True,
                    "inference_rule": f"\\\\tsclient\\ path in a {typ} record (RDP drive redirection)",
                    "session_key": None, "notes": [INFERRED_NOTE],
                    "sources": [{"artifact_id": aid, "item_id": iid, "log_path": vpath, "locator": loc, "line": None,
                                 "raw_line": path, "source": typ, "time_basis": "utc", "app": "RDP"}],
                    "_t": t["utc"]})
    return out


def _link_sessions(sessions, transfers, P):
    bykey = {}
    for s in sessions:
        for k in s["keys"]:
            bykey.setdefault(k, s)
    for n, t in enumerate(sorted(transfers, key=lambda x: (x["_t"] is None, x["_t"] or 0, x["artifact_id"] or 0)), 1):
        t["id"] = n
        t["session_id"], t["session_rule"] = None, None
        if t.get("session_key") and t["session_key"] in bykey:
            t["session_id"], t["session_rule"] = bykey[t["session_key"]]["id"], "session_key"
            continue
        if t["_t"] is None:
            continue
        best = None
        for s in sessions:
            if s["evidence_id"] != t["evidence_id"] or s["app_key"] != t["app_key"]:
                continue
            st = s["start_utc"] if s["start_utc"] is not None else s["_t"]
            if st is None:
                continue
            if s["end_utc"] is not None:
                if st - 60 <= t["_t"] <= s["end_utc"] + 60:
                    best = (s, "time_window")
                    break
            elif st - 60 <= t["_t"] <= st + 4 * 3600 and (best is None or st > (best[0]["start_utc"] or 0)):
                best = (s, "time_window_open")
        if best:
            t["session_id"], t["session_rule"] = best[0]["id"], best[1]
    transfers.sort(key=lambda x: x["id"])


# -------------------------------------------------------------------------------------------- correlation
def _items_by_name(con, names: set[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if not names:
        return out
    try:
        has_rs = con.execute("SELECT 1 FROM sqlite_master WHERE name='recovery_status'").fetchone() is not None
    except sqlite3.Error:
        has_rs = False
    rs_col = "(SELECT status FROM recovery_status r WHERE r.item_id = i.id)" if has_rs else "NULL"
    for part in chunks(sorted(names), 400):
        try:
            rows = con.execute(
                f"SELECT i.id, i.name, i.size, i.sha256, i.evidence_id, i.vpath, i.ctime, f.fs_path, f.deleted, "
                f"f.fn_created, f.mft_entry, f.mft_sequence, {rs_col} FROM items i LEFT JOIN fs_meta f "
                f"ON f.item_id = i.id WHERE i.is_dir = 0 AND lower(i.name) IN ({qmarks(len(part))})", part).fetchall()
        except sqlite3.OperationalError:
            rows = con.execute(
                f"SELECT i.id, i.name, i.size, i.sha256, i.evidence_id, i.vpath, i.ctime, NULL, 0, NULL, NULL, NULL, "
                f"NULL FROM items i WHERE i.is_dir = 0 AND lower(i.name) IN ({qmarks(len(part))})", part).fetchall()
        for r in rows:
            it = dict(zip(("id", "name", "size", "sha256", "ev", "vpath", "ctime", "fs_path", "deleted", "fn_created",
                           "mft_entry", "mft_sequence", "overwrite"), r))
            it["deleted"] = bool(it["deleted"]) or "[recovered by metadata carving]" in (it["vpath"] or "").lower()
            it["path"] = it["fs_path"] or it["vpath"]
            out.setdefault((it["name"] or "").lower(), []).append(it)
        _listing_by_name(con, part, out)
    return out


# quick-triage listing (analyser/ingest/targeted.py, table fs_index): entries that are not case items
LISTING_ONLY = "file-system listing only (content not examined)"


def _listing_by_name(con, part: list[str], out: dict) -> None:
    """Add fs_index entries (no case item) of these names as metadata-only candidates (id None, 'listing' set)."""
    try:
        rows = con.execute(
            f"SELECT id, path, name_lower, size, evidence_id, btime, fn_btime, deleted, mft_ref, mft_seq FROM fs_index "
            f"WHERE name_lower IN ({qmarks(len(part))}) AND is_dir = 0 AND item_id IS NULL", part).fetchall()
    except sqlite3.Error:
        return
    for fid, path, nm, size, ev, bt, fbt, dl, ref, seq in rows:
        out.setdefault(nm, []).append({
            "id": None, "listing": fid, "name": path.rsplit("/", 1)[-1], "size": size, "sha256": None, "ev": ev,
            "vpath": None, "ctime": bt, "fs_path": path, "deleted": bool(dl), "fn_created": fbt, "mft_entry": ref,
            "mft_sequence": seq, "overwrite": None, "path": path})


_TRACE_FIELDS = ("local_path", "target_path", "path", "executable", "executable_path", "file", "file_name", "name",
                 "app")
_OPEN_TYPES = ("win.lnk", "win.jumplist", "win.mru", "document.recent", "user.recent_item")
_EXEC_TYPES = ("win.prefetch", "win.amcache", "win.bam", "win.userassist", "win.shimcache")


def _trace_artifacts(con, names: set[str], types: tuple) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if not names:
        return out
    try:
        rows = con.execute(f"SELECT a.id, a.type, a.ts, a.data, i.evidence_id, a.locator FROM artifacts a JOIN items i ON "
                           f"i.id = a.item_id WHERE a.type IN ({qmarks(len(types))}) LIMIT 500000", types)
    except sqlite3.Error:
        return out
    pf_names = {n[:29]: n for n in names}
    for aid, typ, ts, data, ev, loc in rows:
        d = _d(data)
        hit = set()
        for k in _TRACE_FIELDS:
            v = d.get(k)
            b = basename(v) if isinstance(v, str) else None
            if b in names:
                hit.add(b)
            elif typ == "win.prefetch" and b and b in pf_names:     # Prefetch names are truncated to 29 characters
                hit.add(pf_names[b])
        for b in hit:
            out.setdefault(b, []).append({"id": aid, "type": typ, "ts": ts, "ev": ev, "d": d, "locator": loc})
    return out


def _journal(con, names: set[str]) -> tuple[dict, dict]:
    usn: dict[str, list[dict]] = {}
    lf: dict[str, list[dict]] = {}
    for part in chunks(sorted(names), 400):
        q = qmarks(len(part))
        try:
            for aid, ts, data, ev in con.execute(
                    f"SELECT a.id, a.ts, a.data, i.evidence_id FROM artifacts a JOIN items i ON i.id = a.item_id "
                    f"WHERE a.type = 'win.usn' AND (lower(json_extract(a.data, '$.file_name')) IN ({q}) OR "
                    f"lower(json_extract(a.data, '$.old_name')) IN ({q}))", part + part):
                d = _d(data)
                for k in ("file_name", "old_name"):
                    b = (d.get(k) or "").lower()
                    if b in part:
                        usn.setdefault(b, []).append({"id": aid, "ts": ts, "ev": ev, "d": d, "via": k})
            for aid, ts, data, ev in con.execute(
                    f"SELECT a.id, a.ts, a.data, i.evidence_id FROM artifacts a JOIN items i ON i.id = a.item_id "
                    f"WHERE a.type = 'fs.logfile' AND lower(json_extract(a.data, '$.name')) IN ({q})", part):
                d = _d(data)
                lf.setdefault((d.get("name") or "").lower(), []).append({"id": aid, "ts": ts, "ev": ev, "d": d})
        except sqlite3.Error:
            pass
    return usn, lf


def _correlate(con, transfers, P) -> list[dict]:
    names = {(t["file_name"] or "").lower() for t in transfers if t.get("file_name")}
    names.discard("")
    items = _items_by_name(con, names)
    usn, lf = _journal(con, names)
    opens = _trace_artifacts(con, names, _OPEN_TYPES)
    execs = _trace_artifacts(con, names, _EXEC_TYPES)
    W = P["window_s"]
    after = P["after_days"] * 86400
    matches: list[dict] = []
    sha_cache: dict[str, list] = {}
    for t in transfers:
        nm = (t["file_name"] or "").lower()
        T = t["ts_utc"]
        ev = t["evidence_id"]
        mine: list[dict] = []
        seen = set()
        own = {x.get("artifact_id") for x in t["sources"]}
        own_loc = {x.get("evidence_locator") for x in t["sources"]} - {None}

        def add(rule, conf=None, item=None, art=None, detail=None, ts=None):
            lst = item.get("listing") if item else None
            key = (rule, item["id"] if item else None, art["id"] if art else None, lst)
            if key in seen or (art and (art["id"] in own or art.get("locator") in own_loc)):
                return
            seen.add(key)
            if lst is not None:   # quick-triage listing entry: metadata only, no case item
                detail = f"{detail} \u2014 {LISTING_ONLY}" if detail else LISTING_ONLY
            m = {"transfer_id": t["id"], "item_id": item["id"] if item else None, "artifact_id": art["id"] if art else None,
                 "rule": rule, "confidence": conf or RULES[rule][1], "detail": detail, "ts": ts,
                 "deleted": bool(item and item.get("deleted")), "overwrite": item.get("overwrite") if item else None,
                 "listing": lst is not None}
            mine.append(m)

        if not nm:
            t["notes"].append("The log names the folder, not the individual files: nothing to correlate by name"
                              if t.get("folder") else "No file name recorded: nothing to correlate")
        if T is None and nm:
            t["notes"].append("Transfer time has no derived UTC (zone unknown or not recorded): time-window rules "
                              "(USN, $LogFile, created time, opened / executed after) were not applied")
        paths = [p for p in ((t.get("dst_path"), t.get("src_path")) if t["direction"] != "from_this_device"
                             else (t.get("src_path"), t.get("dst_path"))) if p]
        dst_folder = folder_of(t.get("dst_path") if t["direction"] != "from_this_device" else t.get("src_path"))
        tsclient = bool(_TSCLIENT.search("".join(paths)))
        for it in items.get(nm, []):
            same_ev = it["ev"] == ev
            where = "" if same_ev else " (on another evidence source)"
            if same_ev and not tsclient and any(path_matches(it["path"], p) for p in paths):
                add("full_path", item=it, detail=f"{it['path']}{where}")
            elif tsclient:
                if t["size"] is not None and it["size"] == t["size"]:
                    add("name_size", item=it, detail=f"local copy of a \\\\tsclient\\ file, {it['size']} bytes{where}")
                elif same_ev:
                    add("tsclient_copy", item=it, detail=f"{it['path']}")
            elif t["size"] is not None and it["size"] is not None and it["size"] == t["size"]:
                add("name_size", item=it, detail=f"{it['size']} bytes \u2014 {it['path']}{where}")
            elif same_ev and dst_folder and folder_of(it["path"]) and \
                    (folder_of(it["path"]) == dst_folder or folder_of(it["path"]).endswith(dst_folder)):
                sz = ("size not recorded in the log" if t["size"] is None else
                      f"size differs: log {t['size']}, file {it['size']}")
                add("name_in_folder", conf="medium" if t["size"] is None or it["size"] is None else "low", item=it,
                    detail=f"{it['path']} ({sz})")
            elif same_ev:
                add("name_only", item=it, detail=f"{it['path']}"
                    + (f" (size differs: log {t['size']}, file {it['size']})" if t["size"] is not None
                       and it["size"] is not None else ""))
            if T is not None and same_ev:
                ct = it.get("fn_created") or it.get("ctime")
                if ct and abs(ct - T) <= W:
                    add("mft_created", item=it, ts=ct, detail=f"created {iso(ct)}, {ct - T:+.0f} s from the transfer")
        if T is not None:
            for u in usn.get(nm, []):
                if u["ev"] != ev or u["ts"] is None or abs(u["ts"] - T) > W:
                    continue
                act = u["d"].get("action")
                if act not in ("created", "renamed"):
                    continue
                add("usn_create", art=u, ts=u["ts"], detail=f"USN {act} {u['d'].get('file_name')}"
                    + (f" (was {u['d'].get('old_name')})" if u['d'].get("old_name") else "")
                    + f", {u['ts'] - T:+.0f} s; MFT entry {u['d'].get('mft_entry')}")
                me, ms = u["d"].get("mft_entry"), u["d"].get("mft_sequence")
                if me is not None:
                    for it in items.get(nm, []):
                        if it["ev"] == ev and it.get("mft_entry") == me and (ms is None or it.get("mft_sequence") == ms):
                            add("usn_mft_reference", item=it, detail=f"MFT {me}-{ms}: {it['path']}")
            for x in lf.get(nm, []):
                if x["ev"] == ev and x["ts"] is not None and abs(x["ts"] - T) <= W:
                    add("logfile_name", art=x, ts=x["ts"], detail=f"$LogFile {x['d'].get('action') or ''} "
                        f"{x['d'].get('name')}, {x['ts'] - T:+.0f} s")
            for x in opens.get(nm, []):
                if x["ev"] == ev and x["ts"] is not None and T - W <= x["ts"] <= T + after:
                    add("opened_after", art=x, ts=x["ts"], detail=f"{x['type']} {iso(x['ts'])}, "
                        f"{(x['ts'] - T) / 60:.0f} min after the transfer")
            is_exec = _ext(nm) in EXEC_EXT
            for x in execs.get(nm, []):
                if x["ev"] == ev and x["ts"] is not None and T - W <= x["ts"] <= T + after:
                    add("executed_after", conf="high" if is_exec else "medium", art=x, ts=x["ts"],
                        detail=f"{x['type']} {iso(x['ts'])}, {(x['ts'] - T) / 60:.0f} min after the transfer")
        # other copies with the same SHA-256 as a matched live / deleted file
        for m in list(mine):
            if m["item_id"] is None or CONF_ORDER[m["confidence"]] < 3:
                continue
            it = next((x for x in items.get(nm, []) if x["id"] == m["item_id"]), None)
            sha = it and it.get("sha256")
            if not sha:
                continue
            if sha not in sha_cache:
                sha_cache[sha] = con.execute(
                    "SELECT i.id, i.name, i.evidence_id, i.vpath, f.fs_path, f.deleted FROM items i LEFT JOIN fs_meta f "
                    "ON f.item_id = i.id WHERE i.sha256 = ? LIMIT 50", (sha,)).fetchall() if _has_fs(con) else \
                    [r + (None, 0) for r in con.execute("SELECT id, name, evidence_id, vpath FROM items WHERE "
                                                        "sha256 = ? LIMIT 50", (sha,)).fetchall()]
            for cid_, cname, cev, cvp, cfs, cdel in sha_cache[sha]:
                if cid_ == it["id"]:
                    continue
                add("same_sha256", item={"id": cid_, "deleted": bool(cdel)},
                    detail=f"{cfs or cvp}" + ("" if cev == ev else " (on another evidence source)"))
        # verdict (a quick-triage listing entry counts as a file of the case, marked as listing-only)
        live = [m for m in mine if (m["item_id"] or m.get("listing")) and not m["deleted"]
                and CONF_ORDER[m["confidence"]] >= 2]
        dead = [m for m in mine if (m["item_id"] or m.get("listing")) and m["deleted"]
                and CONF_ORDER[m["confidence"]] >= 2]
        traces = [m for m in mine if m["artifact_id"] and CONF_ORDER[m["confidence"]] >= 2]
        if not nm:
            t["found"], t["found_note"] = "unknown", ("the log names the folder, not the files" if t.get("folder")
                                                      else "no file name recorded")
        elif live:
            t["found"], t["found_note"] = "found", ("matched to a file in the case" if any(m["item_id"] for m in live)
                                                    else f"matched to a file-system entry ({LISTING_ONLY}; run "
                                                         "Process fully to examine it)")
        elif dead:
            ow = sorted({m["overwrite"] for m in dead if m["overwrite"]})
            t["found"] = "found_deleted"
            t["found_note"] = ("only a deleted / recovered entry matches" +
                               ("" if any(m["item_id"] for m in dead) else f" ({LISTING_ONLY})") +
                               (f" \u2014 overwrite status: {', '.join(ow)}" if ow else " \u2014 overwrite status not "
                                "checked (run Deleted-file status)"))
        elif traces:
            t["found"], t["found_note"] = "trace_only", ("file not in the case; journal / shortcut / execution "
                                                         "records of that name exist \u2014 " + NOT_FOUND)
        else:
            t["found"], t["found_note"] = "not_found", NOT_FOUND
        best = max((CONF_ORDER[m["confidence"]] for m in mine), default=0)
        t["best_confidence"] = {3: "high", 2: "medium", 1: "low"}.get(best)
        mine.sort(key=lambda m: (-CONF_ORDER[m["confidence"]], m["rule"], m["item_id"] or 0, m["artifact_id"] or 0))
        matches += mine
    return matches


_HAS_FS: dict = {}


def _has_fs(con) -> bool:
    k = id(con)
    if k not in _HAS_FS:
        _HAS_FS[k] = con.execute("SELECT 1 FROM sqlite_master WHERE name='fs_meta'").fetchone() is not None
    return _HAS_FS[k]


# -------------------------------------------------------------------------------------------- tools + leads
def _truthy(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on", "enabled", "granted", "allowed")
    return bool(v)


def _tools(arts, zones) -> list[dict]:
    out = []
    for a in arts:
        if a["type"] != "remote.tool":
            continue
        d = a["d"]
        flags = {}
        for k, v in d.items():
            kl = k.lower()
            if "password" in kl and "set" not in kl:
                continue
            if any(w in kl for w in ("unattended", "accessib", "screen_capture", "screencapture", "media_projection",
                                     "screen_record")) and _truthy(v):
                flags[k] = v
        fact = str(d.get("fact") or d.get("kind") or "")
        if fact == "accessibility_service_enabled":
            flags["accessibility_service_enabled"] = d.get("component") or d.get("package") or True
        elif fact == "app_ops":
            for op, v in sorted((d.get("ops") or {}).items()):
                if op in ("PROJECT_MEDIA", "BIND_ACCESSIBILITY_SERVICE") and isinstance(v, dict) and \
                        (v.get("last_access") or str(v.get("mode") or "").lower() in ("allow", "allowed", "0")):
                    flags[("screen_capture (app-ops PROJECT_MEDIA)" if op == "PROJECT_MEDIA" else
                           "accessibility (app-ops BIND_ACCESSIBILITY_SERVICE)")] = (
                        f"mode {v.get('mode')}" + (f", last access {v['last_access']}" if v.get("last_access") else ""))
        inst = None
        for k in ("install_ts", "installed", "install_time", "first_install", "first_seen"):
            if d.get(k) not in (None, "") and not isinstance(d.get(k), (list, dict, bool)):
                inst = zones.to_utc(a["ev"], d[k], d.get("time_basis") or "utc")
                break
        if inst is None and fact == "installed" and a["ts"]:
            inst = zones.to_utc(a["ev"], a["ts"], "utc")
        out.append({"artifact_id": a["id"], "item_id": a["item_id"], "evidence_id": a["ev"],
                    "app": app_label(d.get("app")), "app_key": app_key(d.get("app")), "platform": d.get("platform"),
                    "version": d.get("app_version") or d.get("version"), "install_path": d.get("install_path"),
                    "package": d.get("package"), "first_seen": d.get("first_seen"), "last_seen": d.get("last_seen"),
                    "local_id": d.get("local_id") or d.get("alias"), "flags": flags, "fact": fact or None,
                    "install_utc": inst["utc"] if inst else None, "install_basis": inst["utc_basis"] if inst else None,
                    "title": a["title"], "log_path": d.get("log_path") or a["vpath"], "locator": a["locator"]})
    return out


def _leads(con, sessions, tools, zones, P) -> list[dict]:
    leads: list[dict] = []

    def add(kind, ev, title, detail, session=None, art=None, item=None, ts=None, delta=None):
        leads.append({"kind": kind, "label": LEAD_KINDS[kind], "evidence_id": ev, "session_id": session,
                      "artifact_id": art, "item_id": item, "ts": ts, "delta_s": delta, "title": title,
                      "detail": detail})

    N = P["fraud_window_min"] * 60
    inc = [s for s in sessions if s["direction"] == "incoming" and s["start_utc"] is not None]
    evs = sorted({s["evidence_id"] for s in inc})
    events: dict = {}
    if evs:
        q = qmarks(len(evs))
        try:
            for aid, iid, typ, ts, title, data, loc, ev in con.execute(
                    f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, a.locator, i.evidence_id FROM artifacts a "
                    f"JOIN items i ON i.id = a.item_id WHERE i.evidence_id IN ({q}) AND a.ts IS NOT NULL AND a.type IN "
                    f"('finance.transaction', 'chat.message', 'phone.app') ORDER BY a.ts", evs):
                events.setdefault(ev, []).append((aid, iid, typ, ts, title, _d(data), loc))
        except sqlite3.Error:
            pass
    sms_refs = {d.get("message_ref") for evl_ in events.values() for (_a, _i, typ, _t, _ti, d, _l) in evl_
                if typ == "finance.transaction" and d.get("message_ref")}
    for s in inc:
        lo = s["start_utc"]
        hi = (s["end_utc"] or s["start_utc"]) + N
        for aid, iid, typ, ts, title, d, loc in events.get(s["evidence_id"], []):
            if ts < lo or ts > hi:
                continue
            delta = ts - lo
            who = f"{s['app']} session from {s['remote_id'] or s['remote_ip'] or 'unknown remote'}"
            if typ == "finance.transaction":
                if str(d.get("direction") or "").lower() in ("debit", "sent", "out", "paid", "outgoing"):
                    amt = d.get("amount")
                    try:
                        amt_s = f"{float(amt):,.2f}"
                    except (TypeError, ValueError):
                        amt_s = "?"
                    add("debit_after_session", s["evidence_id"],
                        f"Debit {d.get('currency') or 'INR'} {amt_s} "
                        f"{'(bank / UPI SMS)' if d.get('message_ref') else '(' + str(d.get('app') or 'payment app') + ')'}"
                        f" {delta / 60:.0f} min after the start of an incoming {who}",
                        {"app": d.get("app"), "amount": amt, "counterparty": d.get("counterparty") or d.get("vpa"),
                         "upi_ref": d.get("upi_ref"), "record": title}, s["id"], aid, iid, ts, delta)
            elif typ == "chat.message" and str(d.get("direction") or "").lower() == "in" and \
                    "sms" in str(d.get("app") or "").lower():
                text = str(d.get("text") or "")
                if _OTP.search(text):
                    add("otp_after_session", s["evidence_id"],
                        f"OTP / verification SMS from {d.get('sender') or '?'} {delta / 60:.0f} min after the start "
                        f"of an incoming {who}", {"sender": d.get("sender"), "text": text[:300]}, s["id"], aid, iid,
                        ts, delta)
                elif _BANK_SMS.search(text) and _AMOUNT.search(text) and loc not in sms_refs:
                    add("bank_sms_after_session", s["evidence_id"],
                        f"Bank / UPI SMS from {d.get('sender') or '?'} {delta / 60:.0f} min after the start of an "
                        f"incoming {who}", {"sender": d.get("sender"), "text": text[:300]}, s["id"], aid, iid, ts, delta)
            elif typ == "phone.app" and ts > lo:
                pkg = d.get("package") or d.get("identifier")
                add("app_installed_after_session", s["evidence_id"],
                    f"App {pkg} installed {delta / 60:.0f} min after the start of an incoming {who}",
                    {"package": pkg, "installer": d.get("installer")}, s["id"], aid, iid, ts, delta)
    # remote app installed shortly before its first session (per evidence + app)
    first: dict = {}
    for s in sessions:
        if s["start_utc"] is None:
            continue
        k = (s["evidence_id"], s["app_key"])
        if k not in first or s["start_utc"] < first[k]["start_utc"]:
            first[k] = s
    installs = _installs(con, tools)
    W = P["install_window_h"] * 3600
    for (ev, ak), s in sorted(first.items(), key=lambda kv: (kv[0][0] or 0, kv[0][1])):
        cand = [x for x in installs.get((ev, ak), []) if x["utc"] is not None and 0 <= s["start_utc"] - x["utc"] <= W]
        if cand:
            x = max(cand, key=lambda c: c["utc"])
            gap = s["start_utc"] - x["utc"]
            add("installed_before_first_session", ev,
                f"{s['app']} installed {gap / 3600:.1f} h before its first recorded session ({x['what']})",
                {"installed": iso(x["utc"]), "first_session": iso(s["start_utc"]), "source": x["what"],
                 "install_basis": x.get("basis")}, s["id"], x.get("artifact_id"), None, x["utc"], gap)
    # configuration: accessibility / screen capture / unattended access
    for tl in tools:
        for k, v in sorted(tl["flags"].items()):
            kl = k.lower()
            kind = ("unattended_access" if "unattended" in kl else
                    "accessibility_permission" if "accessib" in kl else "screen_capture_permission")
            add(kind, tl["evidence_id"], f"{tl['app']}: {k.replace('_', ' ')} = {v}",
                {"setting": k, "value": v, "record": tl["title"]}, None, tl["artifact_id"], tl["item_id"], None)
    try:
        for aid, iid, ts, data, ev in con.execute(
                "SELECT a.id, a.item_id, a.ts, a.data, i.evidence_id FROM artifacts a JOIN items i ON i.id = a.item_id "
                "WHERE a.type = 'privacy.permission' LIMIT 50000"):
            d = _d(data)
            svc = str(d.get("service") or d.get("permission") or "")
            who = str(d.get("client") or d.get("app") or d.get("package") or "")
            ak = _known_from_ident(who)
            if not ak or not re.search(r"accessib|screencapture|screen_capture|screenrecord|media_projection", svc, re.I):
                continue
            state = str(d.get("state") or d.get("auth_value") or d.get("allowed") or "")
            if state and not re.search(r"allow|grant|true|^2$|^1$|enabled", state, re.I):
                continue
            kind = "accessibility_permission" if re.search("accessib", svc, re.I) else "screen_capture_permission"
            add(kind, ev, f"{KNOWN[ak][0]} ({who}): {svc} {state or 'granted'}",
                {"client": who, "service": svc, "state": state}, None, aid, iid, ts)
    except sqlite3.Error:
        pass
    # same remote ID / IP across devices of the case
    by_id: dict = {}
    by_ip: dict = {}
    for s in sessions:
        r = norm_rid(s.get("remote_id"))
        if r:
            by_id.setdefault((s["app_key"], r), []).append(s)
        if s.get("remote_ip") and not str(s["remote_ip"]).startswith(("127.", "::1")):
            by_ip.setdefault(str(s["remote_ip"]), []).append(s)
    for (ak, r), ss in sorted(by_id.items()):
        evs_ = sorted({x["evidence_id"] for x in ss})
        if len(evs_) > 1:
            for e in evs_:
                add("same_remote_id_across_devices", e, f"{ss[0]['app']} remote ID {ss[0]['remote_id']} also "
                    f"connected to {len(evs_) - 1} other device(s) of this case", {"remote_id": ss[0]["remote_id"],
                                                                                  "evidence_ids": evs_},
                    next(x["id"] for x in ss if x["evidence_id"] == e))
    for ip, ss in sorted(by_ip.items()):
        evs_ = sorted({x["evidence_id"] for x in ss})
        if len(evs_) > 1:
            for e in evs_:
                add("same_remote_ip_across_devices", e, f"Remote IP {ip} seen on {len(evs_)} devices of this case",
                    {"remote_ip": ip, "evidence_ids": evs_}, next(x["id"] for x in ss if x["evidence_id"] == e))
    leads.sort(key=lambda x: (x["evidence_id"] or 0, x["ts"] is None, x["ts"] or 0, x["kind"]))
    return leads


def _known_from_ident(v: str) -> str | None:
    low = (v or "").lower()
    for k, (lab, pkgs, exes) in KNOWN.items():
        if any(p and p in low for p in pkgs) or any(e and e in low for e in exes) or \
                re.sub(r"[^a-z0-9]", "", lab.lower()) in re.sub(r"[^a-z0-9]", "", low):
            return k
    return None


def _installs(con, tools) -> dict:
    out: dict = {}
    for tl in tools:
        if tl["install_utc"] is not None:
            out.setdefault((tl["evidence_id"], tl["app_key"]), []).append(
                {"utc": tl["install_utc"], "what": f"remote-tool record {tl['artifact_id']}", "basis": tl["install_basis"],
                 "artifact_id": tl["artifact_id"]})
    try:
        for aid, ts, data, ev, typ in con.execute(
                "SELECT a.id, a.ts, a.data, i.evidence_id, a.type FROM artifacts a JOIN items i ON i.id = a.item_id "
                "WHERE a.type IN ('phone.app', 'win.program.installed', 'program.install') AND a.ts IS NOT NULL "
                "LIMIT 200000"):
            d = _d(data)
            ident = " ".join(str(d.get(k) or "") for k in ("package", "identifier", "name", "display_name", "path",
                                                           "install_location"))
            ak = _known_from_ident(ident)
            if ak:
                out.setdefault((ev, ak), []).append({"utc": ts, "what": f"{typ} record {aid}", "artifact_id": aid,
                                                     "basis": "UTC as recorded"})
    except sqlite3.Error:
        pass
    return out


def _other_case_leads(con, path: str | None, res: dict) -> None:
    """Remote IDs / IPs of this case also present in other cases of the workstation intelligence index."""
    if not path:
        return
    try:
        from . import intel, intel_store as store
        if not os.path.exists(store.store_path()):
            return
        ident = intel.case_ident(con, path)
        idents = {}
        for s in res["sessions"]:
            for t, v, disp in intel_identifiers({"app": s["app"], "remote_id": s["remote_id"],
                                                 "remote_ip": s["remote_ip"]}, include_ip=True):
                idents.setdefault((t, v), (disp, s))
        if not idents:
            return
        scon = store.connect()
        try:
            k: dict = {}
            keyed = {(t, store.ident_key(scon, t, v, k)): (t, v) for (t, v) in idents}
            fam = store.family(scon, ident["case_key"], ident.get("origin_key"))
            found = store.lookup(scon, list(keyed), fam)
        finally:
            scon.close()
        for kk, rows in found.items():
            disp, s = idents[keyed[kk]]
            names = sorted({r["case_name"] for r in rows if r.get("case_name")})
            if names:
                res["leads"].append({"kind": "remote_id_in_other_case", "label": LEAD_KINDS["remote_id_in_other_case"],
                                     "evidence_id": s["evidence_id"], "session_id": s["id"], "artifact_id": None,
                                     "item_id": None, "ts": s["start_utc"], "delta_s": None,
                                     "title": f"{disp} also seen in {len(names)} other case(s): {', '.join(names[:3])}",
                                     "detail": {"other_cases": names[:20], "identifier": disp,
                                                "note": "Cross-case index: same identifier, not necessarily the same "
                                                        "person."}})
    except Exception:  # noqa: BLE001 - the intelligence index is optional
        return


# ============================================================================================ persistence
def _has_tables(con) -> bool:
    try:
        return con.execute("SELECT 1 FROM sqlite_master WHERE name='ra_runs'").fetchone() is not None
    except sqlite3.Error:
        return False


def counts(res: dict) -> dict:
    tr = res["transfers"]
    return {"sessions": len(res["sessions"]), "transfers": len(tr), "matches": len(res["matches"]),
            "leads": len(res["leads"]), "tools": len(res["tools"]),
            "not_found": sum(1 for t in tr if t["found"] in ("not_found", "trace_only")),
            "found_deleted": sum(1 for t in tr if t["found"] == "found_deleted"),
            "inferred": sum(1 for t in tr if t["inferred"])}


def rebuild(case, actor=None, params: dict | None = None, trigger: str = "manual") -> dict:
    """Recompute and store the derived tables (idempotent). Audited. Caller commits."""
    con = case.db
    res = analyse(con, params)
    _other_case_leads(con, getattr(case, "path", None), res)
    con.execute("DELETE FROM ra_matches")
    con.execute("DELETE FROM ra_transfers")
    con.execute("DELETE FROM ra_sessions")
    con.execute("DELETE FROM ra_leads")
    for s in res["sessions"]:
        con.execute("INSERT INTO ra_sessions(id, evidence_id, app, platform, direction, local_id, remote_id, remote_name,"
                    " remote_ip, remote_port, user, session_type, auth, start_utc, end_utc, duration_s, start_raw, "
                    "time_basis, utc_basis, tz_name, keys, sources, merge_rule, primary_artifact_id, inferred, "
                    f"inference_rule) VALUES ({qmarks(26)})",
                    (s["id"], s["evidence_id"], s["app"], s["platform"], s["direction"], _str(s["local_id"]),
                     _str(s["remote_id"]), _str(s["remote_name"]), _str(s["remote_ip"]), s["remote_port"],
                     _str(s["user"]), _str(s["session_type"]), _str(s["auth"]), s["start_utc"], s["end_utc"],
                     s["duration_s"], s["start_raw"], s["time_basis"], s["utc_basis"], s["tz_name"],
                     json.dumps(s["keys"]), json.dumps(s["sources"], ensure_ascii=False), s["merge_rule"],
                     s["primary_artifact_id"], int(bool(s.get("inferred"))), s.get("inference_rule")))
    for t in res["transfers"]:
        con.execute("INSERT INTO ra_transfers(id, evidence_id, artifact_id, session_id, session_rule, app, platform, "
                    "direction, file_name, src_path, dst_path, size, ts_utc, ts_raw, time_basis, utc_basis, tz_name, "
                    "status, method, inferred, inference_rule, sources, found, found_note, best_confidence, notes, "
                    f"folder, files_count) VALUES ({qmarks(28)})",
                    (t["id"], t["evidence_id"], t["artifact_id"], t["session_id"], t["session_rule"], t["app"],
                     t["platform"], t["direction"], t["file_name"], t["src_path"], t["dst_path"], t["size"], t["ts_utc"],
                     t["ts_raw"], t["time_basis"], t["utc_basis"], t["tz_name"], t["status"], t["method"],
                     int(bool(t["inferred"])), t["inference_rule"], json.dumps(t["sources"], ensure_ascii=False),
                     t["found"], t["found_note"], t["best_confidence"], json.dumps(t["notes"], ensure_ascii=False),
                     t.get("folder"), t.get("files_count")))
    for m in res["matches"]:
        con.execute("INSERT INTO ra_matches(transfer_id, item_id, artifact_id, rule, confidence, detail, ts, deleted, "
                    "overwrite) VALUES (?,?,?,?,?,?,?,?,?)",
                    (m["transfer_id"], m["item_id"], m["artifact_id"], m["rule"], m["confidence"], m["detail"], m["ts"],
                     int(m["deleted"]), m["overwrite"]))
    for x in res["leads"]:
        con.execute("INSERT INTO ra_leads(evidence_id, kind, session_id, artifact_id, item_id, ts, delta_s, title, "
                    "detail) VALUES (?,?,?,?,?,?,?,?,?)",
                    (x["evidence_id"], x["kind"], x["session_id"], x["artifact_id"], x["item_id"], x["ts"],
                     x["delta_s"], x["title"], json.dumps(x["detail"], ensure_ascii=False, default=str)))
    c = counts(res)
    con.execute("INSERT INTO ra_runs(at, actor, trigger, version, params, counts) VALUES (?,?,?,?,?,?)",
                (time.time(), actor, trigger, VERSION, json.dumps(res["params"], sort_keys=True),
                 json.dumps({**c, "artifact_count": res["artifact_count"]}, sort_keys=True)))
    case.audit("remote_access.correlated", actor, None,
               {"trigger": trigger, "version": VERSION, "params": res["params"], **c,
                "derived": "derived tables only; artifacts and evidence unchanged"})
    return c


def _str(v):
    return None if v in (None, "") else str(v)


MOBILE_INPUT_TYPES = ("phone.app", "app.usage", "app.notification", "phone.event")


def derive_mobile(case, actor=None) -> int:
    """remote.tool facts / inferred sessions derived from installed-app, usage, notification and event records of
    phones (analyser/extract/parsers/mobile/_remote.py ``derive_indicators``), per evidence. Idempotent: rows written
    by a previous run (data.derived_at_finalise) are replaced. Each derived record is attached to the item of the
    first record it was derived from."""
    try:
        from analyser.extract.parsers.mobile._remote import derive_indicators
    except ImportError:
        return 0
    from analyser.ingest.job import flatten
    con = case.db
    old = [r[0] for r in con.execute("SELECT id FROM artifacts WHERE type LIKE 'remote.%' AND json_valid(data) AND "
                                     "json_extract(data, '$.derived_at_finalise') = 1")]
    for part in chunks(old, 500):
        con.execute(f"DELETE FROM fts_artifacts WHERE rowid IN ({qmarks(len(part))})", part)
        con.execute(f"DELETE FROM artifacts WHERE id IN ({qmarks(len(part))})", part)
    per_ev: dict = {}
    for aid, iid, typ, ts, title, data, loc, ev in con.execute(
            f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, a.locator, i.evidence_id FROM artifacts a JOIN "
            f"items i ON i.id = a.item_id WHERE a.type IN ({qmarks(len(MOBILE_INPUT_TYPES))}) ORDER BY a.id "
            f"LIMIT 300000", MOBILE_INPUT_TYPES):
        per_ev.setdefault(ev, []).append({"type": typ, "ts": ts, "title": title, "data": _d(data), "locator": loc,
                                          "_item": iid})
    n = 0
    for ev, arts in sorted(per_ev.items(), key=lambda kv: kv[0] or 0):
        by_loc = {a["locator"]: a["_item"] for a in arts if a["locator"]}
        try:
            out = derive_indicators([{k: v for k, v in a.items() if k != "_item"} for a in arts])
        except Exception:  # noqa: BLE001 - a decoder problem must not fail the finalise
            continue
        for x in out:
            d = dict(x.get("data") or {})
            src = d.get("derived_from")
            srcs = src if isinstance(src, list) else [src]
            item = next((by_loc[s_] for s_ in srcs if s_ in by_loc), arts[0]["_item"])
            d["derived_at_finalise"] = 1
            title = x.get("title") or x["type"]
            aid = con.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) VALUES "
                              "(?,?,?,?,?,?,?)", (item, x["type"], "Executable" if x["type"] == "remote.tool" else "Log",
                                                  x.get("ts"), title[:300], json.dumps(d, ensure_ascii=False),
                                                  x.get("locator"))).lastrowid
            con.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, title[:300], flatten(d)))
            n += 1
    if n or old:
        case.audit("remote_access.mobile_derived", actor, None, {"records": n, "replaced": len(old)})
    return n


def on_ingest_finalise(case, actor):
    con = case.db
    try:
        derive_mobile(case, actor or "system")
    except Exception:  # noqa: BLE001 - finalise must never fail the ingest
        pass
    try:
        if con.execute(f"SELECT 1 FROM artifacts WHERE type IN ({qmarks(len(TYPES))}) LIMIT 1", TYPES).fetchone() is None \
                and con.execute("SELECT 1 FROM artifacts WHERE type IN ('win.lnk','win.jumplist') AND "
                                "instr(lower(data), 'tsclient') > 0 LIMIT 1").fetchone() is None:
            if _has_tables(con) and con.execute("SELECT 1 FROM ra_runs LIMIT 1").fetchone() is None:
                return None
        if not _has_tables(con):
            return None
        last = _last_run(con)
        return rebuild(case, actor or "system", last["params"] if last else None, trigger="finalise")
    except Exception:  # noqa: BLE001 - finalise must never fail the ingest
        return None


def _last_run(con) -> dict | None:
    try:
        r = con.execute("SELECT id, at, actor, trigger, version, params, counts FROM ra_runs ORDER BY id DESC "
                        "LIMIT 1").fetchone()
    except sqlite3.Error:
        return None
    if not r:
        return None
    return {"id": r[0], "at": r[1], "actor": r[2], "trigger": r[3], "version": r[4], "params": _d(r[5]),
            "counts": _d(r[6])}


def _stored(con) -> dict:
    """The stored result in the shape analyse() returns."""
    def rows(sql):
        cur = con.execute(sql)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    ss = rows("SELECT * FROM ra_sessions ORDER BY id")
    for s in ss:
        s["keys"] = json.loads(s["keys"] or "[]")
        s["sources"] = json.loads(s["sources"] or "[]")
        s["app_key"] = app_key(s["app"])
        s["inferred"] = bool(s.get("inferred"))
    tr = rows("SELECT * FROM ra_transfers ORDER BY id")
    for t in tr:
        t["sources"] = json.loads(t["sources"] or "[]")
        t["notes"] = json.loads(t["notes"] or "[]")
        t["inferred"] = bool(t["inferred"])
        t["app_key"] = app_key(t["app"])
    ms = rows("SELECT transfer_id, item_id, artifact_id, rule, confidence, detail, ts, deleted, overwrite FROM "
              "ra_matches ORDER BY id")
    for m in ms:
        m["deleted"] = bool(m["deleted"])
    ls = rows("SELECT * FROM ra_leads ORDER BY id")
    for x in ls:
        x["detail"] = _d(x["detail"])
        x["label"] = LEAD_KINDS.get(x["kind"], x["kind"])
    return {"sessions": ss, "transfers": tr, "matches": ms, "leads": ls}


def result(con, path: str | None = None) -> dict:
    """Stored result when there is one, else computed live (read-only / portable cases, before the first run)."""
    last = _last_run(con) if _has_tables(con) else None
    if last:
        res = _stored(con)
        res["tools"] = _tools(_load(con), Zones(con))
        res["params"], res["version"], res["live"], res["run"] = last["params"], last["version"], False, last
        n = con.execute(f"SELECT COUNT(*) FROM artifacts WHERE type IN ({qmarks(len(TYPES))})", TYPES).fetchone()[0]
        res["stale"] = n != (last["counts"] or {}).get("artifact_count", n)
        return res
    res = analyse(con)
    _other_case_leads(con, path, res)
    res.update(live=True, run=None, stale=False)
    return res


# ============================================================================================ views
def _ev_labels(con) -> dict:
    return {r[0]: r[1] for r in con.execute("SELECT id, label FROM evidence")}


def _filter_ev(rows, evidence_id):
    return [r for r in rows if not evidence_id or r.get("evidence_id") == evidence_id]


def summary(res: dict, evl: dict, evidence_id: int | None = None) -> dict:
    ss = _filter_ev(res["sessions"], evidence_id)
    tr = _filter_ev(res["transfers"], evidence_id)
    ld = _filter_ev(res["leads"], evidence_id)
    tl = _filter_ev(res["tools"], evidence_id)
    apps = sorted({x["app"] for x in ss + tr + tl})
    per_ev = {}
    for x in res["sessions"] + res["transfers"] + res["tools"]:
        per_ev.setdefault(x.get("evidence_id"), 0)
        per_ev[x.get("evidence_id")] += 1
    return {"apps": apps, "apps_found": len(apps),
            "sessions": {"total": len(ss), "incoming": sum(1 for s in ss if s["direction"] == "incoming"),
                         "outgoing": sum(1 for s in ss if s["direction"] == "outgoing"),
                         "unknown": sum(1 for s in ss if s["direction"] not in ("incoming", "outgoing"))},
            "transfers": {"total": len(tr), "to_this_device": sum(1 for t in tr if t["direction"] == "to_this_device"),
                          "from_this_device": sum(1 for t in tr if t["direction"] == "from_this_device"),
                          "unknown": sum(1 for t in tr if t["direction"] not in ("to_this_device", "from_this_device")),
                          "inferred": sum(1 for t in tr if t["inferred"])},
            "files_not_found": sum(1 for t in tr if t["found"] in ("not_found", "trace_only")),
            "files_deleted": sum(1 for t in tr if t["found"] == "found_deleted"),
            "fraud_leads": len(ld),
            "zone_unknown": sum(1 for s in ss if s["start_utc"] is None) + sum(1 for t in tr if t["ts_utc"] is None),
            "evidence": [{"evidence_id": e, "label": evl.get(e), "records": n} for e, n in sorted(
                per_ev.items(), key=lambda kv: kv[0] or 0)],
            "live": res.get("live"), "stale": res.get("stale"), "run": res.get("run"), "params": res.get("params"),
            "version": res.get("version") or VERSION, "lead_note": LEAD_NOTE, "inferred_note": INFERRED_NOTE,
            "rules": {k: {"label": v[0], "confidence": v[1]} for k, v in RULES.items()}, "lead_kinds": LEAD_KINDS}


def _session_out(s, evl):
    o = {k: v for k, v in s.items() if not k.startswith("_")}
    o["evidence"] = evl.get(s["evidence_id"])
    o["start_iso"], o["end_iso"] = iso(s["start_utc"]), iso(s["end_utc"])
    return o


def _transfer_out(t, evl, matches_by_t, items: dict | None = None):
    o = {k: v for k, v in t.items() if not k.startswith("_")}
    o["evidence"] = evl.get(t["evidence_id"])
    o["ts_iso"] = iso(t["ts_utc"])
    ms = matches_by_t.get(t["id"], [])
    best = None
    for m in ms:
        lst = m.get("listing") or (not m["item_id"] and not m.get("artifact_id") and LISTING_ONLY in (m["detail"] or ""))
        if (m["item_id"] or lst) and (best is None or CONF_ORDER[m["confidence"]] > CONF_ORDER[best["confidence"]]
                                      or (best["item_id"] is None and m["item_id"] and CONF_ORDER[m["confidence"]]
                                          == CONF_ORDER[best["confidence"]])):
            best = m
    o["matched"] = ({"item_id": best["item_id"], "rule": best["rule"], "confidence": best["confidence"],
                     "detail": best["detail"], "deleted": best["deleted"], "overwrite": best["overwrite"],
                     "listing_only": not best["item_id"]}
                    if best else None)
    o["match_count"] = len(ms)
    return o


def _q(x: dict, q: str) -> bool:
    if not q:
        return True
    hay = " ".join(str(v) for k, v in x.items() if isinstance(v, (str, int, float)) and not k.startswith("_")).lower()
    return all(w in hay for w in q.lower().split())


# ============================================================================================ export + report
def xlsx_build(book, con, params: dict, info: dict):
    """Sheets "Sessions", "File transfers", "Matches", "Leads" for xlsx_export kind ``remote_access``
    (params: evidence_id?)."""
    from .xlsx_export import col
    res = result(con)
    evl = _ev_labels(con)
    ev = params.get("evidence_id")
    try:
        ev = int(ev) if ev not in (None, "") else None
    except (TypeError, ValueError):
        ev = None
    info["filters"] = {"evidence_id": ev} if ev else {}
    info["order"] = "Time ascending (records without a derived UTC time last)"
    info["parameters"] = res.get("params")
    info["rule_set_version"] = res.get("version") or VERSION
    info["note"] = (LEAD_NOTE + " " + INFERRED_NOTE + " Times: derived UTC with the basis stated per row; the raw "
                    "value is kept beside it.")
    sh = book.sheet("Sessions", [
        col("id", "Session", "int"), col("ev", "Evidence", "text"), col("app", "App", "short", 16),
        col("dir", "Direction", "short"), col("rid", "Remote ID", "text"), col("rname", "Remote name", "text"),
        col("ip", "Remote IP", "short", 16), col("user", "User", "short"), col("start", "Start (UTC derived)", "date"),
        col("end", "End (UTC derived)", "date"), col("dur", "Duration (s)", "int"), col("raw", "Start as recorded", "text"),
        col("basis", "Time basis", "long"), col("type", "Session type", "short"), col("auth", "Authentication", "short"),
        col("merge", "Grouped records", "long"), col("src", "Source records (file:line)", "long")])
    for s in _filter_ev(res["sessions"], ev):
        sh.append([s["id"], evl.get(s["evidence_id"]), s["app"], s["direction"], s["remote_id"], s["remote_name"],
                   s["remote_ip"], s["user"], s["start_utc"], s["end_utc"],
                   int(s["duration_s"]) if s.get("duration_s") is not None else None, s["start_raw"],
                   s["utc_basis"], s["session_type"], s["auth"], s["merge_rule"], _src_text(s["sources"])])
    mbt = _matches_by_t(res["matches"])
    sh = book.sheet("File transfers", [
        col("id", "Transfer", "int"), col("ev", "Evidence", "text"), col("app", "App", "short", 16),
        col("dir", "Direction", "short", 16), col("file", "File", "text"), col("src", "Source path", "path"),
        col("dst", "Destination path", "path"), col("size", "Size (bytes)", "int"), col("ts", "Time (UTC derived)", "date"),
        col("raw", "Time as recorded", "text"), col("basis", "Time basis", "long"), col("st", "Status (log)", "short"),
        col("sess", "Session", "int"), col("srule", "Session link", "short"), col("inf", "Inferred", "short"),
        col("infr", "Inference rule", "long"), col("found", "In the case", "text"), col("note", "Note", "long"),
        col("item", "Matched item", "int"), col("rule", "Match rule", "text"), col("conf", "Confidence", "short"),
        col("srcs", "Source records (file:line)", "long")])
    for t in _filter_ev(res["transfers"], ev):
        o = _transfer_out(t, evl, mbt)
        m = o["matched"] or {}
        sh.append([t["id"], evl.get(t["evidence_id"]), t["app"], t["direction"], t["file_name"], t["src_path"],
                   t["dst_path"], t["size"], t["ts_utc"], t["ts_raw"], t["utc_basis"], t["status"], t["session_id"],
                   t["session_rule"], t["inferred"], t["inference_rule"], t["found"], t["found_note"], m.get("item_id"),
                   RULES.get(m.get("rule"), (m.get("rule"),))[0] if m else None, m.get("confidence"),
                   _src_text(t["sources"])])
    sh = book.sheet("Matches", [col("t", "Transfer", "int"), col("rule", "Rule", "short", 20),
                                col("label", "Rule description", "long"), col("conf", "Confidence", "short"),
                                col("item", "Item", "int"), col("art", "Record", "int"), col("detail", "Detail", "long"),
                                col("ts", "Time (UTC)", "date"), col("del", "Deleted", "short"),
                                col("ow", "Overwrite status", "short")])
    tids = {t["id"] for t in _filter_ev(res["transfers"], ev)}
    for m in res["matches"]:
        if m["transfer_id"] in tids:
            sh.append([m["transfer_id"], m["rule"], RULES.get(m["rule"], ("",))[0], m["confidence"], m["item_id"],
                       m["artifact_id"], m["detail"], m["ts"], m["deleted"], m["overwrite"]])
    sh = book.sheet("Leads", [col("kind", "Indicator", "text"), col("ev", "Evidence", "text"),
                              col("title", "Lead (investigative aid, not evidence)", "long"),
                              col("ts", "Time (UTC)", "date"), col("delta", "Minutes after session start", "num"),
                              col("sess", "Session", "int"), col("art", "Record", "int"), col("item", "Item", "int"),
                              col("detail", "Detail", "long")])
    for x in _filter_ev(res["leads"], ev):
        sh.append([x["label"], evl.get(x["evidence_id"]), x["title"], x["ts"],
                   round(x["delta_s"] / 60, 1) if x.get("delta_s") is not None else None, x["session_id"],
                   x["artifact_id"], x["item_id"], x["detail"]])


def _src_text(srcs) -> str:
    return "; ".join(f"{(s.get('log_path') or '').split('/')[-1]}:{s.get('line') or '?'} (record {s.get('artifact_id')})"
                     for s in srcs)


def _matches_by_t(ms) -> dict:
    out: dict = {}
    for m in ms:
        out.setdefault(m["transfer_id"], []).append(m)
    return out


def report_section(b, letter: str | None = None) -> list[dict]:
    """Annex "Remote access and file transfers" (report_render include option ``remote_access``)."""
    con = b.con
    try:
        res = result(con, getattr(b.case, "path", None))
    except Exception as e:  # noqa: BLE001
        return [{"t": "note", "tone": "warn", "text": f"Remote-access analysis not available: {e}"}]
    evl = _ev_labels(con)
    s = summary(res, evl)
    blocks: list[dict] = [{"t": "p", "text": (
        "Remote-control sessions and files sent or received through remote-access tools (AnyDesk, TeamViewer, "
        "Remote Desktop, AirDroid and others), as recorded in the logs, configuration and databases of those tools. "
        "Each transferred file was compared with the files of the case using the named rules below; a transfer with "
        "no match is flagged \u201c" + NOT_FOUND + "\u201d. Times are UTC derived as stated per row (the value as "
        f"recorded is kept beside it). Rule-set version {res.get('version') or VERSION}; parameters: "
        + ", ".join(f"{k} = {v}" for k, v in sorted((res.get("params") or DEFAULTS).items())) + ".")}]
    try:   # targeted processing scope (analyser/ingest/targeted.py): say what was NOT analysed
        from analyser.ingest.targeted import annex_header
        _th = annex_header(con)
        if _th:
            blocks.insert(0, {"t": "note", "tone": "warn", "text": _th})
    except Exception:  # noqa: BLE001
        pass
    if res.get("stale"):
        blocks.append({"t": "note", "tone": "warn", "text": "The stored analysis is older than the records it was "
                                                           "built from; re-run it from the Remote access page."})
    blocks.append({"t": "kv", "rows": [
        {"k": "Remote tools found", "v": ", ".join(s["apps"]) or "none"},
        {"k": "Sessions", "v": f"{s['sessions']['total']} ({s['sessions']['incoming']} incoming, "
                               f"{s['sessions']['outgoing']} outgoing)"},
        {"k": "File transfers", "v": f"{s['transfers']['total']} ({s['transfers']['to_this_device']} to the device, "
                                     f"{s['transfers']['from_this_device']} from it; {s['transfers']['inferred']} "
                                     "inferred)"},
        {"k": "Transferred files not found in the case", "v": str(s["files_not_found"])},
        {"k": "Investigative leads (fraud indicators)", "v": str(s["fraud_leads"])}]})
    rows = []
    for x in res["sessions"][:500]:
        rows.append([str(x["id"]), evl.get(x["evidence_id"]) or "", x["app"], x["direction"],
                     " / ".join(str(v) for v in (x["remote_id"], x["remote_name"], x["remote_ip"]) if v) or "\u2014",
                     b.human(x["start_utc"]) if x["start_utc"] is not None else f"{x['start_raw']} (local, zone unknown)",
                     x["utc_basis"] or ""])
    blocks += [{"t": "subhead", "text": "Sessions"},
               {"t": "table", "columns": [{"label": "#", "w": 4, "align": "right"}, {"label": "Evidence", "w": 12},
                                          {"label": "App", "w": 11}, {"label": "Direction", "w": 9},
                                          {"label": "Remote (ID / name / IP)", "w": 20}, {"label": "Start", "w": 16},
                                          {"label": "Time basis", "w": 28}],
                "rows": rows, "empty": "No remote-access sessions were found."}]
    mbt = _matches_by_t(res["matches"])
    rows = []
    for t in res["transfers"][:1000]:
        o = _transfer_out(t, evl, mbt)
        m = o["matched"]
        if m and m.get("item_id"):
            b.ref(m["item_id"], f"Annex {letter}" if letter else "Annex")
        arrow = {"to_this_device": "\u2192 in", "from_this_device": "\u2190 out"}.get(t["direction"], "?")
        rows.append([str(t["id"]), t["app"] + (" [inferred]" if t["inferred"] else ""), arrow, t["file_name"] or "",
                     t["dst_path"] or t["src_path"] or "",
                     b.human(t["ts_utc"]) if t["ts_utc"] is not None else f"{t['ts_raw']} (zone unknown)",
                     (f"item {m['item_id']} \u2014 {m['rule']} ({m['confidence']})" + (" [deleted]" if m["deleted"]
                                                                                        else "")) if m else
                     t["found_note"] or ""])
    blocks += [{"t": "subhead", "text": "File transfers"},
               {"t": "table", "columns": [{"label": "#", "w": 4, "align": "right"}, {"label": "App", "w": 11},
                                          {"label": "Dir.", "w": 5}, {"label": "File", "w": 16},
                                          {"label": "Path", "w": 22, "mono": True}, {"label": "Time", "w": 15},
                                          {"label": "In the case", "w": 27}],
                "rows": rows, "empty": "No file transfers were found."}]
    if any(t["inferred"] for t in res["transfers"]):
        blocks.append({"t": "note", "tone": "info", "text": INFERRED_NOTE})
    blocks += [{"t": "subhead", "text": "Matching rules"},
               {"t": "table", "columns": [{"label": "Rule", "w": 18}, {"label": "Meaning", "w": 64},
                                          {"label": "Confidence", "w": 12}],
                "rows": [[k, v[0], v[1]] for k, v in RULES.items()], "empty": "\u2014"}]
    lrows = [[x["label"], evl.get(x["evidence_id"]) or "", x["title"], b.human(x["ts"]) if x["ts"] else ""]
             for x in res["leads"][:500]]
    blocks += [{"t": "subhead", "text": "Fraud indicators (investigative leads)"},
               {"t": "note", "tone": "warn", "text": LEAD_NOTE},
               {"t": "table", "columns": [{"label": "Indicator", "w": 22}, {"label": "Evidence", "w": 12},
                                          {"label": "Lead", "w": 50}, {"label": "When", "w": 16}],
                "rows": lrows, "empty": "No indicators."}]
    return blocks


def remote_access_insights(con, add):
    """Overview insight card when sessions exist (analyser/api/insights.py)."""
    if not _has_tables(con):
        return
    last = _last_run(con)
    if not last:
        return
    c = last["counts"] or {}
    if not c.get("sessions") and not c.get("transfers"):
        return
    leads = c.get("leads") or 0
    add("warn" if leads or c.get("not_found") else "info",
        f"Remote access: {c.get('sessions', 0)} session(s), {c.get('transfers', 0)} file transfer(s)",
        f"{c.get('not_found', 0)} transferred file(s) not found in the case; {leads} investigative lead(s) "
        "(fraud indicators, not evidence).", {"view": "remote-access", "params": {}})


# ============================================================================================ API
def _state(request):
    from analyser.api.state import actor_of, state_of
    return state_of(request), actor_of(request)


def _res(case):
    return result(case.db, getattr(case, "path", None))


@router.get("/cases/{c}/remote-access/status")
def ra_status(c: str, request: Request):
    st, _ = _state(request)
    with st.ro(c) as case:
        con = case.db
        has = _has_tables(con)
        last = _last_run(con) if has else None
        n = con.execute(f"SELECT COUNT(*) FROM artifacts WHERE type IN ({qmarks(len(TYPES))})", TYPES).fetchone()[0]
        return {"tables": has, "run": last, "artifacts": n, "defaults": DEFAULTS, "limits": LIMITS, "version": VERSION,
                "stale": bool(last and n != (last["counts"] or {}).get("artifact_count", n))}


@router.get("/cases/{c}/remote-access/summary")
def ra_summary(c: str, request: Request, evidence_id: int | None = None):
    st, _ = _state(request)
    with st.ro(c) as case:
        res = _res(case)
        return summary(res, _ev_labels(case.db), evidence_id)


@router.get("/cases/{c}/remote-access/sessions")
def ra_sessions(c: str, request: Request, evidence_id: int | None = None, app: str | None = None,
                direction: str | None = None, q: str = ""):
    st, _ = _state(request)
    with st.ro(c) as case:
        res = _res(case)
        evl = _ev_labels(case.db)
    out = [_session_out(s, evl) for s in _filter_ev(res["sessions"], evidence_id)
           if (not app or s["app"] == app) and (not direction or s["direction"] == direction) and _q(s, q)]
    ntr: dict = {}
    for t in res["transfers"]:
        if t["session_id"]:
            ntr[t["session_id"]] = ntr.get(t["session_id"], 0) + 1
    for s in out:
        s["transfers"] = ntr.get(s["id"], 0)
    return {"sessions": out, "total": len(out)}


@router.get("/cases/{c}/remote-access/sessions/{sid}")
def ra_session(c: str, sid: int, request: Request):
    st, _ = _state(request)
    with st.ro(c) as case:
        res = _res(case)
        evl = _ev_labels(case.db)
    s = next((x for x in res["sessions"] if x["id"] == sid), None)
    if s is None:
        raise HTTPException(404, "Session not found")
    mbt = _matches_by_t(res["matches"])
    return {"session": _session_out(s, evl),
            "transfers": [_transfer_out(t, evl, mbt) for t in res["transfers"] if t["session_id"] == sid],
            "leads": [x for x in res["leads"] if x["session_id"] == sid]}


@router.get("/cases/{c}/remote-access/transfers")
def ra_transfers(c: str, request: Request, evidence_id: int | None = None, app: str | None = None,
                 direction: str | None = None, found: str | None = None, confidence: str | None = None,
                 inferred: str | None = None, session_id: int | None = None, q: str = ""):
    st, _ = _state(request)
    with st.ro(c) as case:
        res = _res(case)
        evl = _ev_labels(case.db)
    mbt = _matches_by_t(res["matches"])
    out = []
    for t in _filter_ev(res["transfers"], evidence_id):
        if app and t["app"] != app or direction and t["direction"] != direction or \
                found and t["found"] not in found.split(",") or session_id and t["session_id"] != session_id:
            continue
        if inferred in ("1", "true") and not t["inferred"] or inferred in ("0", "false") and t["inferred"]:
            continue
        if confidence and (t["best_confidence"] or "none") != confidence:
            continue
        if not _q(t, q):
            continue
        out.append(_transfer_out(t, evl, mbt))
    return {"transfers": out, "total": len(out), "rules": {k: {"label": v[0], "confidence": v[1]}
                                                           for k, v in RULES.items()}}


@router.get("/cases/{c}/remote-access/transfers/{tid}")
def ra_transfer(c: str, tid: int, request: Request):
    st, _ = _state(request)
    with st.ro(c) as case:
        res = _res(case)
        con = case.db
        evl = _ev_labels(con)
        t = next((x for x in res["transfers"] if x["id"] == tid), None)
        if t is None:
            raise HTTPException(404, "Transfer not found")
        ms = [dict(m) for m in res["matches"] if m["transfer_id"] == tid]
        ids = sorted({m["item_id"] for m in ms if m["item_id"]})
        info = {}
        for part in chunks(ids, 500):
            for iid, name, vpath, ev in con.execute(f"SELECT id, name, vpath, evidence_id FROM items WHERE id IN "
                                                    f"({qmarks(len(part))})", part):
                info[iid] = {"name": name, "vpath": vpath, "evidence": evl.get(ev)}
        aids = sorted({m["artifact_id"] for m in ms if m["artifact_id"]})
        ainfo = {}
        for part in chunks(aids, 500):
            for aid, typ, title, iid in con.execute(f"SELECT id, type, title, item_id FROM artifacts WHERE id IN "
                                                    f"({qmarks(len(part))})", part):
                ainfo[aid] = {"type": typ, "title": title, "item_id": iid}
    for m in ms:
        m["rule_label"] = RULES.get(m["rule"], (m["rule"],))[0]
        m["item"] = info.get(m["item_id"])
        m["record"] = ainfo.get(m["artifact_id"])
        m["ts_iso"] = iso(m["ts"])
    sess = next((x for x in res["sessions"] if x["id"] == t["session_id"]), None)
    return {"transfer": _transfer_out(t, evl, _matches_by_t(res["matches"])), "matches": ms,
            "session": _session_out(sess, evl) if sess else None}


@router.get("/cases/{c}/remote-access/leads")
def ra_leads(c: str, request: Request, evidence_id: int | None = None, kind: str | None = None):
    st, _ = _state(request)
    with st.ro(c) as case:
        res = _res(case)
        evl = _ev_labels(case.db)
    out = []
    for x in _filter_ev(res["leads"], evidence_id):
        if kind and x["kind"] != kind:
            continue
        y = dict(x)
        y["evidence"] = evl.get(x["evidence_id"])
        y["ts_iso"] = iso(x["ts"])
        out.append(y)
    return {"leads": out, "total": len(out), "note": LEAD_NOTE, "kinds": LEAD_KINDS}


@router.get("/cases/{c}/remote-access/tools")
def ra_tools(c: str, request: Request, evidence_id: int | None = None):
    st, _ = _state(request)
    with st.ro(c) as case:
        res = _res(case)
        evl = _ev_labels(case.db)
    out = []
    for tl in _filter_ev(res["tools"], evidence_id):
        y = dict(tl)
        y["evidence"] = evl.get(tl["evidence_id"])
        out.append(y)
    return {"tools": out}


@router.get("/cases/{c}/remote-access/raw")
def ra_raw(c: str, request: Request, item_id: int, line: int | None = None, context: int = 6):
    """Lines of a log file around ``line`` (1-based) from the extracted text of the item."""
    context = max(0, min(int(context or 0), 40))
    st, _ = _state(request)
    with st.ro(c) as case:
        r = case.db.execute("SELECT i.name, i.vpath, f.content FROM items i LEFT JOIN fts_items f ON f.rowid = i.id "
                            "WHERE i.id = ?", (item_id,)).fetchone()
    if not r:
        raise HTTPException(404, "Item not found")
    name, vpath, content = r
    if not content:
        return {"item_id": item_id, "name": name, "vpath": vpath, "lines": [], "available": False,
                "note": "The text of this file was not extracted (open the item to read it)."}
    lines = content.splitlines()
    if line is None or line < 1:
        lo, hi = 0, min(len(lines), 2 * context + 1)
    else:
        lo, hi = max(0, line - 1 - context), min(len(lines), line + context)
    return {"item_id": item_id, "name": name, "vpath": vpath, "available": True, "line": line,
            "total_lines": len(lines),
            "lines": [{"n": i + 1, "text": lines[i][:2000], "hit": line is not None and i + 1 == line}
                      for i in range(lo, hi)]}


def run_job(case_path: str, job_id: int, params: dict | None, actor: str | None):
    from analyser.api import jobs as case_jobs
    from analyser.core.case import Case
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "correlate")
        c = rebuild(case, actor, params, trigger="manual")
        case.db.commit()
        case.job_update(job_id, status="done", phase="done", result=c, finished_at=time.time(),
                        message=f"{c['sessions']} session(s), {c['transfers']} transfer(s), {c['leads']} lead(s)")
        return c
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except sqlite3.Error:
            pass
        case_jobs._fail(case_path, job_id, exc)
        raise
    finally:
        case.close()


def _quiet(*a):
    try:
        run_job(*a)
    except BaseException:  # noqa: BLE001 - recorded on the job row
        pass


@router.post("/cases/{c}/remote-access/rebuild")
def ra_rebuild(c: str, request: Request, body: dict = Body(default={}), wait: bool = False):
    st, actor = _state(request)
    try:
        params = _params(body.get("params") if isinstance(body.get("params"), dict) else body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    with st.rw(c) as case:
        if not _has_tables(case.db):
            raise HTTPException(409, "This case has no remote-access tables (read-only or older case)")
        busy = case.db.execute("SELECT id FROM jobs WHERE kind = 'remote_access' AND status IN ('queued','running')"
                               ).fetchone()
        if busy:
            raise HTTPException(409, f"Remote-access analysis already running (job {busy[0]})")
        job_id = case.job_create("remote_access", {"params": params, "actor": actor})
        path = case.path
    if wait:
        try:
            c_ = run_job(path, job_id, params, actor)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(500, f"Remote-access analysis failed: {type(e).__name__}: {e}")
        return {"job_id": job_id, "result": c_}
    st.start_job_thread(path, job_id, _quiet, path, job_id, params, actor)
    return {"job_id": job_id}
