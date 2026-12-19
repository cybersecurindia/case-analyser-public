"""Shared logic of the mobile remote-access decoders (android/remote_apps.py, ios/remote_apps.py).

Not a decoder module itself (leading underscore; load_all only imports android/ and ios/ modules). Produces the
remote-access artifact types of the shared contract:

  remote.session        one remote-control / screen-sharing session (or a record that implies one: ``inferred``)
  remote.file_transfer  one file sent / received through a remote tool
  remote.tool           presence / configuration / permission facts about a remote tool on the device

Locator: ``remote:<app key>:<file name>:<line or row>``. Every data dict carries ``app``, ``app_key``, ``platform``
and ``source`` ('log' | 'config' | 'db' | 'event'); time keys follow analyser/core/timezones.py (``time_basis``
'utc' or 'local_unknown', ``ts_raw``, ``ts_local``) so the case time-zone feature can re-base device-local log times
with the zone the examiner sets or the zone detected on the phone (persist.sys.timezone / iOS settings).

Honesty rules (court use): a field is filled only when the record states it; interpretations that go beyond the
literal record (a screen-capture permission access read as "a screen-sharing session", a column guessed to be a
file name) carry ``inferred: true`` and the ``inference_rule`` used. Raw lines are kept (``raw_line``).
Formats and sources: docs/validation/remote-access-mobile.md.
"""
from __future__ import annotations

import datetime as _dt
import plistlib
import re
import sqlite3
from typing import Iterable, Optional

from ....core import timezones as tzs
from .. import art as _art

# ============================================================================ catalogue
# key, display name, Android packages (exact) / package prefixes, iOS bundle-id prefixes, notes.
# Package names are those published on the vendors' Google Play / App Store listings; the iOS bundle ids are matched
# by vendor PREFIX because the exact ids were not confirmed from a public source.
CATALOGUE: list[dict] = [
    {"key": "anydesk", "name": "AnyDesk", "android": ["com.anydesk.anydeskandroid"],
     "android_prefix": ["com.anydesk."], "ios_prefix": ["com.anydesk."]},
    {"key": "teamviewer", "name": "TeamViewer", "android": [
        "com.teamviewer.quicksupport.market", "com.teamviewer.host.market", "com.teamviewer.teamviewer.market.mobile"],
     "android_prefix": ["com.teamviewer."], "ios_prefix": ["com.teamviewer."]},
    {"key": "airdroid", "name": "AirDroid", "android": [
        "com.sand.airdroid", "com.sand.airdroidbiz", "com.sand.airmirror", "com.sand.aircast"],
     "android_prefix": ["com.sand."], "ios_prefix": ["com.sand."]},
    {"key": "rustdesk", "name": "RustDesk", "android": ["com.carriez.flutter_hbb"],
     "android_prefix": ["com.carriez."], "ios_prefix": ["com.carriez."]},
    {"key": "zoho_assist", "name": "Zoho Assist", "android": ["com.zoho.assist.agent", "com.zoho.assist"],
     "android_prefix": ["com.zoho.assist"], "ios_prefix": ["com.zoho.assist"]},
    {"key": "splashtop", "name": "Splashtop", "android": ["com.splashtop.sos", "com.splashtop.remote.pad.v2"],
     "android_prefix": ["com.splashtop."], "ios_prefix": ["com.splashtop."]},
    {"key": "apowermirror", "name": "ApowerMirror", "android": ["com.apowersoft.mirror"],
     "android_prefix": ["com.apowersoft.mirror"], "ios_prefix": ["com.apowersoft."]},
    {"key": "vysor", "name": "Vysor", "android": ["com.koushikdutta.vysor"],
     "android_prefix": ["com.koushikdutta.vysor"], "ios_prefix": []},
    {"key": "chrome_remote_desktop", "name": "Chrome Remote Desktop", "android": ["com.google.chromeremotedesktop"],
     "android_prefix": [], "ios_prefix": ["com.google.chromeremotedesktop"]},
    {"key": "ms_remote_desktop", "name": "Microsoft Remote Desktop", "android": ["com.microsoft.rdc.androidx",
                                                                                 "com.microsoft.rdc.android"],
     "android_prefix": [], "ios_prefix": ["com.microsoft.rdc"]},
    {"key": "vnc_viewer", "name": "RealVNC Viewer", "android": ["com.realvnc.viewer.android"],
     "android_prefix": ["com.realvnc."], "ios_prefix": ["com.realvnc."]},
    {"key": "anyviewer", "name": "AnyViewer", "android": ["com.aomei.anyviewer"],
     "android_prefix": ["com.aomei."], "ios_prefix": ["com.aomei."]},
    {"key": "sunlogin", "name": "Sunlogin (AweSun)", "android": ["com.oray.sunlogin"],
     "android_prefix": ["com.oray."], "ios_prefix": ["com.oray."]},
    {"key": "todesk", "name": "ToDesk", "android": ["youqu.android.todesk"],
     "android_prefix": ["youqu.android.todesk"], "ios_prefix": []},
    {"key": "logmein_rescue", "name": "LogMeIn Rescue", "android": ["com.logmein.rescuemobile"],
     "android_prefix": ["com.logmein.rescue"], "ios_prefix": ["com.logmein.rescue"]},
]
BY_KEY = {c["key"]: c for c in CATALOGUE}
_ANDROID_EXACT = {p: c for c in CATALOGUE for p in c["android"]}

# Path patterns for the targeted remote-access module (glob, case-insensitive, platform-tagged).
_ANDROID_DIRS = ("*/data/data/{p}/*", "*/data/user/*/{p}/*", "*/data/user_de/*/{p}/*", "*/Android/data/{p}/*",
                 "*/Android/media/{p}/*")


def _path_patterns() -> list[dict]:
    out: list[dict] = []
    for c in CATALOGUE:
        for p in c["android"]:
            out += [{"glob": g.format(p=p), "platform": "android", "app": c["name"]} for g in _ANDROID_DIRS]
        for b in c["ios_prefix"]:
            out += [{"glob": f"*/Library/Preferences/{b}*.plist", "platform": "ios", "app": c["name"]},
                    {"glob": f"*AppDomain-{b}*", "platform": "ios", "app": c["name"]},
                    {"glob": f"*/{b}*/*", "platform": "ios", "app": c["name"]}]
    out += [
        # generic Android indicators (system state the remote decoders and the derivation read)
        {"glob": "*/system/users/*/settings_secure.xml", "platform": "android", "app": None},
        {"glob": "*/system/appops.xml", "platform": "android", "app": None},
        {"glob": "*/system/appops_accesses.xml", "platform": "android", "app": None},
        {"glob": "*/system/packages.xml", "platform": "android", "app": None},
        {"glob": "*/system/packages.list", "platform": "android", "app": None},
        {"glob": "*/usagestats/*", "platform": "android", "app": None},
        {"glob": "*/notification_history/*", "platform": "android", "app": None},
        {"glob": "*/property/persistent_properties", "platform": "android", "app": None},
        {"glob": "*/data/local/tmp/scrcpy-server*", "platform": "android", "app": "scrcpy"},
        # iOS pattern-of-life / app inventory (usage of remote apps, broadcasts)
        {"glob": "*/CoreDuet/Knowledge/KnowledgeC.db*", "platform": "ios", "app": None},
        {"glob": "*/Biome/streams/*", "platform": "ios", "app": None},
        {"glob": "*/RMAdminStore-*.sqlite*", "platform": "ios", "app": None},
        {"glob": "*/FrontBoard/applicationState.db*", "platform": "ios", "app": None},
        {"glob": "*/Containers/Data/Application/*/Library/Preferences/*.plist", "platform": "ios", "app": None},
        {"glob": "*/Containers/Data/Application/*/.com.apple.mobile_container_manager.metadata.plist",
         "platform": "ios", "app": None},
    ]
    return out


PATH_PATTERNS: list[dict] = _path_patterns()


# ============================================================================ path helpers
def norm_path(ctx) -> str:
    p = (getattr(ctx, "path", None) or "")
    n = (getattr(ctx, "name", None) or "")
    full = p if p and (not n or p.replace("\\", "/").rstrip("/").endswith(n.replace("\\", "/").split("/")[-1])) \
        else (p.rstrip("/\\") + "/" + n if p else n)
    return full.replace("\\", "/")


def base_name(ctx) -> str:
    return norm_path(ctx).rstrip("/").rsplit("/", 1)[-1]


def platform_of(path: str) -> str:
    low = path.lower()
    if "/containers/data/application/" in low or "appdomain-" in low or "/private/var/mobile/" in low or \
            "/containers/shared/appgroup/" in low or "/mobile/library/" in low:
        return "ios"
    return "android"


def app_for_package(pkg: Optional[str], platform: str = "android") -> Optional[dict]:
    if not pkg:
        return None
    pkg = pkg.strip().lower()
    if platform == "android" and pkg in _ANDROID_EXACT:
        return _ANDROID_EXACT[pkg]
    for c in CATALOGUE:
        pref = c["android_prefix"] if platform == "android" else c["ios_prefix"]
        exact = c["android"] if platform == "android" else []
        if pkg in exact or any(pkg.startswith(x.lower()) for x in pref):
            return c
    return None


def app_for_any_id(ident: Optional[str]) -> Optional[dict]:
    """Package OR bundle id (platform unknown)."""
    return app_for_package(ident, "android") or app_for_package(ident, "ios")


def app_from_path(path: str, platform: str) -> tuple[Optional[dict], Optional[str]]:
    """(catalogue entry, package / bundle id) from a directory segment of the path."""
    segs = [s for s in path.lower().split("/") if s][:-1]
    for s in segs:
        if s.startswith("appdomain-"):
            s = s[len("appdomain-"):]
        c = app_for_package(s, platform)
        if c:
            return c, s
    return None, None


# ============================================================================ artifact helpers
def _iso(ts) -> Optional[str]:
    if ts is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(float(ts), _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def mk(type_: str, ts, title: str, data: dict, app: dict, platform: str, file: str, row) -> dict:
    d = {"app": app["name"], "app_key": app["key"], "platform": platform}
    d.update({k: v for k, v in data.items() if v not in (None, "", [], {})})
    return _art(type_, ts, title, d, f"remote:{app['key']}:{file}:{row}")


def t_utc(raw, ts, assumed: Optional[str] = None) -> dict:
    if ts is None:
        return {}
    d = tzs.stamp(raw, None, tzs.UTC)
    if assumed:
        d["time_basis_assumed"] = assumed
    return d


def t_local(raw, local: Optional[_dt.datetime]) -> tuple[Optional[float], dict]:
    """Device-local wall clock, zone unknown: epoch read as if UTC (re-based later by the time-zone feature)."""
    if local is None:
        return None, {}
    ts, _ = tzs.local_to_epoch(local, None)
    return ts, tzs.stamp(raw, local, tzs.LOCAL_UNKNOWN)


def _dtp(s: str, fmts: Iterable[str]) -> Optional[_dt.datetime]:
    s = s.strip()
    for f in fmts:
        try:
            return _dt.datetime.strptime(s, f)
        except ValueError:
            continue
    return None


def session_key(app: dict, remote_id, start_ts) -> str:
    return f"{app['key']}|{remote_id or '?'}|{_iso(start_ts) or '?'}"


def decode_text(data: bytes) -> str:
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    if len(data) > 8 and data[1:8:2] == b"\x00\x00\x00\x00":
        return data.decode("utf-16-le", "replace")
    return data.decode("utf-8", "replace")


def _fname(p: Optional[str]) -> Optional[str]:
    if not p:
        return None
    p = p.strip().strip("'\"").rstrip("/\\")
    return re.split(r"[\\/]", p)[-1] or None


def _status(msg: str) -> str:
    m = msg.lower()
    if re.search(r"fail|error|abort", m):
        return "failed"
    if re.search(r"cancel", m):
        return "cancelled"
    if re.search(r"finish|complete|done|success", m):
        return "completed"
    return "unknown"


class Sessions:
    """Groups log events into sessions: an open session is closed by an end event, a new start, or end of file."""

    def __init__(self, app: dict, platform: str, file: str, log_path: str, assumed: Optional[str] = None):
        self.app, self.platform, self.file, self.log_path, self.assumed = app, platform, file, log_path, assumed
        self.cur: Optional[dict] = None
        self.arts: list = []

    def start(self, ts, tkeys: dict, line_no: int, raw: str, **fields):
        if self.cur and not self.cur.get("_got_end") and fields.get("remote_id") and \
                self.cur.get("remote_id") in (None, fields.get("remote_id")) and \
                self.cur.get("direction") == fields.get("direction", self.cur.get("direction")) and \
                ts is not None and self.cur.get("start_ts") is not None and abs(ts - self.cur["start_ts"]) < 120:
            self.update(**{k: v for k, v in fields.items() if v})   # same session announced twice
            return
        self.close()
        self.cur = {"start_ts": ts, "_tkeys": tkeys, "_line": line_no, "raw_line": raw[:500], **fields}

    def update(self, **fields):
        if self.cur is not None:
            for k, v in fields.items():
                if v not in (None, "") and not self.cur.get(k):
                    self.cur[k] = v

    def end(self, ts, raw: str):
        if self.cur is None:
            return
        self.cur["end_ts"] = ts
        self.cur["end_line"] = raw[:300]
        self.cur["_got_end"] = True
        self.close()

    def key(self) -> Optional[str]:
        if not self.cur:
            return None
        return session_key(self.app, self.cur.get("remote_id") or self.cur.get("remote_ip"), self.cur.get("start_ts"))

    def close(self):
        s, self.cur = self.cur, None
        if not s:
            return
        st, en = s.get("start_ts"), s.get("end_ts")
        tkeys = s.pop("_tkeys", {})
        line = s.pop("_line", 0)
        s.pop("_got_end", None)
        s.pop("start_ts", None)
        s.pop("end_ts", None)
        d = {"direction": s.pop("direction", None) or "unknown", "start_ts": _iso(st), "end_ts": _iso(en),
             "duration_s": round(en - st, 3) if st is not None and en is not None and en >= st else None,
             "session_type": s.pop("session_type", None) or "control", "source": "log",
             "log_path": self.log_path, "session_key": session_key(self.app, s.get("remote_id") or s.get("remote_ip"),
                                                                   st), **tkeys}
        d.update(s)
        who = d.get("remote_name") or d.get("remote_id") or d.get("remote_ip") or "unknown peer"
        title = f"{self.app['name']} {d['direction']} session · {who}"
        self.arts.append(mk("remote.session", st, title, d, self.app, self.platform, self.file, line))


def transfer(app: dict, platform: str, file: str, line_no: int, ts, tkeys: dict, raw: str, log_path: str,
             direction: str, path: Optional[str], skey: Optional[str], status: str, **extra) -> dict:
    name = _fname(path)
    d = {"direction": direction, "file_name": name, "src_path": path if direction == "from_this_device" else None,
         "dst_path": path if direction == "to_this_device" else None, "path_as_logged": path,
         "session_key": skey, "status": status, "method": "file_manager", "source": "log", "raw_line": raw[:500],
         "log_path": log_path, "ts": _iso(ts), **tkeys, **extra}
    d.setdefault("inferred", False)
    arrow = {"to_this_device": "received", "from_this_device": "sent"}.get(direction, "transferred")
    return mk("remote.file_transfer", ts, f"{app['name']}: file {arrow} · {name or path or '?'}", d, app, platform,
              file, line_no)


def tool(app: dict, platform: str, file: str, row, ts, title: str, data: dict) -> dict:
    return mk("remote.tool", ts, f"{app['name']}: {title}", data, app, platform, file, row)


# ============================================================================ AnyDesk
ANYDESK_ASSUMED = ("interpreted as UTC (AnyDesk trace; public DFIR research on the desktop client reports UTC; "
                   "not verified for the mobile client) - verify against a known event")
AD_LINE = re.compile(r"^\s*(info|warning|error|debug|trace|fatal)\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?)"
                     r"\s+(.*?)\s+(\S+)\s+-\s+(.*)$", re.I)
AD_CONN = re.compile(r"^\s*(Incoming|Outgoing)\s+(\d{4}-\d\d-\d\d),?\s+(\d\d:\d\d(?::\d\d)?)\s+(\S+)\s+(\d+)"
                     r"(?:\s+(\d+))?", re.I)
_AD_IN = re.compile(r"Incoming session request:\s*(.*?)\s*\((\d+)\)", re.I)
_AD_OUT = re.compile(r"Connecting to\s+['\"]?(\d{6,12}|[\w.-]+@[\w.-]+)", re.I)
_AD_LOGIN = re.compile(r"Logged in from ([0-9a-fA-F.:]+?):(\d+)", re.I)
_AD_AUTH = re.compile(r"Authenticated (?:with|by) (.*)", re.I)
_AD_ACCEPT = re.compile(r"Accept(?:ing|ed)(?: session)? from\s*(\S+)", re.I)
_AD_ROS = re.compile(r"Remote OS:\s*(.*)", re.I)
_AD_RVER = re.compile(r"Remote version:\s*(.*)", re.I)
_AD_CID = re.compile(r"Client[- ]ID:\s*(\d+)", re.I)
_AD_VER = re.compile(r"\bAnyDesk (?:version|Android)\s*[:v]?\s*([\d.]+)", re.I)
_AD_END = re.compile(r"Session (?:stopped|closed|ended)|Closing session|session closed|Connection closed", re.I)
_AD_PREP = re.compile(r"Preparing files in\s*['\"]?(.*?)['\"]?\s*\.?$", re.I)
_AD_FILE = re.compile(r"(?:file|download|upload)\w*.*?['\"]([^'\"]{1,400})['\"]", re.I)
_AD_RECV = re.compile(r"receiv|download|incoming file|writ", re.I)
_AD_SEND = re.compile(r"send|upload|outgoing file|read(?:ing)? file", re.I)


def is_anydesk_trace(head: bytes) -> bool:
    s = decode_text(head[:16384])
    return sum(1 for ln in s.splitlines()[:60] if AD_LINE.match(ln)) >= 1 and "-" in s


def _auth(s: str) -> str:
    low = s.lower()
    if "password" in low or "passphrase" in low or "passwd" in low:
        return "password"
    if "token" in low:
        return "token"
    if "accept" in low or "user" in low:
        return "accepted_by_user"
    return s.strip()[:80]


def parse_anydesk_trace(text: str, app: dict, platform: str, file: str, log_path: str, limit: int):
    ses = Sessions(app, platform, file, log_path, ANYDESK_ASSUMED)
    arts: list = []
    local_ids, versions, first, last = set(), set(), None, None
    for i, raw in enumerate(text.splitlines(), 1):
        if len(arts) + len(ses.arts) >= limit:
            break
        m = AD_LINE.match(raw)
        if not m:
            continue
        lvl, tss, _mid, comp, msg = m.groups()
        dt = _dtp(tss.split(".")[0], ("%Y-%m-%d %H:%M:%S",))
        ts = dt.replace(tzinfo=_dt.timezone.utc).timestamp() if dt else None
        tk = t_utc(tss, ts, ANYDESK_ASSUMED)
        if ts is not None:
            first = ts if first is None else min(first, ts)
            last = ts if last is None else max(last, ts)
        if (x := _AD_CID.search(msg)):
            local_ids.add(x.group(1))
        if (x := _AD_VER.search(msg)):
            versions.add(x.group(1))
        if (x := _AD_IN.search(msg)):
            ses.start(ts, tk, i, raw, direction="incoming", remote_name=x.group(1) or None, remote_id=x.group(2),
                      local_id=next(iter(local_ids), None))
        elif (x := _AD_OUT.search(msg)):
            ses.start(ts, tk, i, raw, direction="outgoing", remote_id=x.group(1), local_id=next(iter(local_ids), None))
        elif (x := _AD_LOGIN.search(msg)):
            ses.update(remote_ip=x.group(1), remote_port=int(x.group(2)),
                       ip_note="address in AnyDesk's 'Logged in from' line, as logged (may be relay-facing)")
        elif (x := _AD_AUTH.search(msg)):
            ses.update(auth=_auth(x.group(1)), auth_raw=x.group(1).strip()[:120])
        elif (x := _AD_ACCEPT.search(msg)):
            ses.update(auth="accepted_by_user", auth_raw=msg.strip()[:120])
        elif (x := _AD_ROS.search(msg)):
            ses.update(remote_os=x.group(1).strip()[:120])
        elif (x := _AD_RVER.search(msg)):
            ses.update(remote_version=x.group(1).strip()[:60])
        elif _AD_END.search(msg):
            ses.end(ts, raw)
        elif (x := _AD_PREP.search(msg)):
            arts.append(transfer(app, platform, file, i, ts, tk, raw, log_path, "unknown", x.group(1), ses.key(),
                                 "unknown", note="'Preparing files in' names the folder files were prepared from; "
                                                 "the direction is not stated by the line"))
        elif "file" in msg.lower() and (x := _AD_FILE.search(msg)):
            low = msg.lower()
            direction = "to_this_device" if _AD_RECV.search(low) and not _AD_SEND.search(low) else \
                "from_this_device" if _AD_SEND.search(low) and not _AD_RECV.search(low) else "unknown"
            arts.append(transfer(app, platform, file, i, ts, tk, raw, log_path, direction, x.group(1), ses.key(),
                                 _status(msg), component=comp,
                                 direction_rule=None if direction == "unknown" else
                                 "wording of the log line (receive/download/write vs send/upload/read)"))
    ses.close()
    arts = ses.arts + arts
    if local_ids or versions or first is not None:
        arts.append(tool(app, platform, file, "summary", first, "trace log present",
                         {"fact": "trace_log", "local_id": ", ".join(sorted(local_ids)) or None,
                          "app_version": ", ".join(sorted(versions)) or None, "first_seen": _iso(first),
                          "last_seen": _iso(last), "source": "log", "log_path": log_path,
                          **t_utc(_iso(first), first, ANYDESK_ASSUMED)}))
    return arts


_AD_CONN_AUTH = {"user": "accepted_by_user", "passwd": "password", "password": "password", "token": "token",
                 "rejected": "rejected"}


def parse_anydesk_connections(text: str, app: dict, platform: str, file: str, log_path: str, limit: int):
    arts = []
    for i, raw in enumerate(text.splitlines(), 1):
        if len(arts) >= limit:
            break
        m = AD_CONN.match(raw)
        if not m:
            continue
        dirn, d, t, auth, rid, lid = m.groups()
        dt = _dtp(f"{d} {t}", ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"))
        ts = dt.replace(tzinfo=_dt.timezone.utc).timestamp() if dt else None
        data = {"direction": dirn.lower(), "remote_id": rid, "local_id": lid, "auth": _AD_CONN_AUTH.get(
            auth.lower(), auth), "auth_raw": auth, "start_ts": _iso(ts), "session_type": "control", "source": "log",
            "raw_line": raw[:500], "log_path": log_path, "session_key": session_key(app, rid, ts),
            **t_utc(f"{d} {t}", ts, ANYDESK_ASSUMED)}
        if auth.lower() == "rejected":
            data["status"] = "rejected"
        arts.append(mk("remote.session", ts, f"{app['name']} {dirn.lower()} session · {rid}"
                       + (" (rejected)" if auth.lower() == "rejected" else ""), data, app, platform, file, i))
    return arts


_KV = re.compile(r"^\s*([A-Za-z][\w.\-]*)\s*=\s*(.*?)\s*$")
_SECRET = re.compile(r"pass|pwd|token|secret|key_pair|privkey|salt|hash|cert|fpr", re.I)
_INTEREST = re.compile(r"(?:^|[._\-]|[a-z])(?:id|ID|Id)(?:$|[._\-])|alias|name|user|email|account|device|"
                       r"unattend|interactive|access|permission|server|relay|rendezvous|host|last|connect|session|"
                       r"version|install|enable|profile|whitelist|acl|partner|peer", re.I)


def config_facts(pairs: Iterable[tuple[str, str]], max_keys: int = 60) -> dict:
    """Interesting configuration keys; secrets reported only as 'set' (never their value)."""
    out: dict = {}
    for k, v in pairs:
        if len(out) >= max_keys:
            break
        if _SECRET.search(k):
            out[k] = "(set)" if str(v).strip() not in ("", "''", '""', "0", "None") else "(empty)"
        elif _INTEREST.search(k):
            out[k] = str(v)[:200]
    return out


def parse_kv_config(text: str, app: dict, platform: str, file: str, log_path: str):
    pairs = [m.groups() for m in map(_KV.match, text.splitlines()) if m]
    facts = config_facts(pairs)
    if not facts:
        return []
    d = {"fact": "configuration", "config": facts, "source": "config", "log_path": log_path}
    if app["key"] == "anydesk":
        kv = dict(pairs)
        d["local_id"] = kv.get("ad.anynet.id")
        d["alias"] = kv.get("ad.anynet.alias")
        d["unattended_password_set"] = True if any("pwd_hash" in k and v for k, v in kv.items()) else None
    return [tool(app, platform, file, "config", None, f"configuration ({file})", d)]


# ============================================================================ TeamViewer
TV_LOG = re.compile(r"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d)(?:\.\d+)?\s+(\d+)\s+(\d+)\s+(\S+)\s+(.*)$")
TV_LOG2 = re.compile(r"^\[?(\d{4}[-/]\d\d[-/]\d\d[ T]\d\d:\d\d:\d\d)(?:[.,]\d+)?\]?\s+(.*)$")
TV_CONN = re.compile(r"^(\d{6,12})\t([^\t]*)\t(\d\d-\d\d-\d{4} \d\d:\d\d:\d\d)\t(\d\d-\d\d-\d{4} \d\d:\d\d:\d\d)?\t?"
                     r"([^\t]*)\t?([^\t]*)\t?([^\t]*)")
TV_ASSUMED = ("interpreted as UTC (TeamViewer connection list; public DFIR research on the desktop client reports "
              "UTC; not verified for the mobile client) - verify against a known event")
_TV_PART = re.compile(r"AddParticipant:\s*\[(\d+),[^\]]*\](?:\s*type=(\d+))?(?:\s*name=(.*))?", re.I)
_TV_IN = re.compile(r"incoming (?:connection|session)|Remote session initiated|session (?:started|initiated)|"
                    r"Connection (?:established|accepted)", re.I)
_TV_PEER = re.compile(r"(?:partner|participant|remote|from)\s*(?:id)?\s*[:=]?\s*\[?(\d{9,10})\b", re.I)
_TV_END = re.compile(r"SessionTerminate|Session (?:ended|closed|terminated)|RemoveParticipant|Connection closed|"
                     r"session end", re.I)
_TV_PUNCH = re.compile(r"punch received a=([0-9a-fA-F.:]+?):(\d+)", re.I)
_TV_WRITE = re.compile(r"\bWrite file\s+(.+)$", re.I)
_TV_SEND = re.compile(r"\bSend file\s+(.+)$", re.I)
_TV_MYID = re.compile(r"\b(?:My ID|Own ID|ClientID|TeamViewer ID)\s*[:=]?\s*(\d{9,10})\b", re.I)
_TV_VER = re.compile(r"\bTeamViewer\b.*?\b[Vv]ersion\s*[:=]?\s*([\d.]+)|^Version:\s*([\d.]+)")


def is_teamviewer_log(head: bytes) -> bool:
    s = decode_text(head[:16384])
    lines = s.splitlines()[:80]
    return any(TV_LOG.match(ln) for ln in lines) or \
        ("teamviewer" in s.lower() and any(TV_LOG2.match(ln) for ln in lines))


def parse_teamviewer_log(text: str, app: dict, platform: str, file: str, log_path: str, limit: int):
    ses = Sessions(app, platform, file, log_path)
    arts: list = []
    my_ids, versions, first, last = set(), set(), None, None
    for i, raw in enumerate(text.splitlines(), 1):
        if len(arts) + len(ses.arts) >= limit:
            break
        m = TV_LOG.match(raw)
        if m:
            tss, msg = m.group(1), m.group(5)
        else:
            m2 = TV_LOG2.match(raw)
            if not m2:
                if (x := _TV_VER.search(raw)):
                    versions.add(x.group(1) or x.group(2))
                continue
            tss, msg = m2.group(1), m2.group(2)
        dt = _dtp(tss.replace("T", " ").replace("-", "/"), ("%Y/%m/%d %H:%M:%S",))
        ts, tk = t_local(tss, dt)
        if ts is not None:
            first = ts if first is None else min(first, ts)
            last = ts if last is None else max(last, ts)
        if (x := _TV_MYID.search(msg)):
            my_ids.add(x.group(1))
        if (x := _TV_VER.search(msg)):
            versions.add(x.group(1) or x.group(2))
        if (x := _TV_PART.search(msg)):
            if ses.cur is None:
                ses.start(ts, tk, i, raw, direction="unknown", remote_id=x.group(1),
                          remote_name=(x.group(3) or "").strip() or None)
            else:
                ses.update(remote_id=x.group(1), remote_name=(x.group(3) or "").strip() or None)
        elif _TV_IN.search(msg):
            peer = _TV_PEER.search(msg)
            ses.start(ts, tk, i, raw, direction="incoming" if re.search(r"incoming", msg, re.I) else "unknown",
                      remote_id=peer.group(1) if peer else None)
        elif (x := _TV_PUNCH.search(msg)):
            ses.update(remote_ip=x.group(1), remote_port=int(x.group(2)),
                       ip_note="address in TeamViewer's 'punch received' line, as logged")
        elif _TV_END.search(msg):
            ses.end(ts, raw)
        elif (x := _TV_WRITE.search(msg)):
            arts.append(transfer(app, platform, file, i, ts, tk, raw, log_path, "to_this_device", x.group(1).strip(),
                                 ses.key(), "unknown", direction_rule="'Write file' (file written on this device)"))
        elif (x := _TV_SEND.search(msg)):
            arts.append(transfer(app, platform, file, i, ts, tk, raw, log_path, "from_this_device",
                                 x.group(1).strip(), ses.key(), "unknown",
                                 direction_rule="'Send file' (file sent from this device)"))
    ses.close()
    arts = ses.arts + arts
    if first is not None or my_ids:
        arts.append(tool(app, platform, file, "summary", first, "log present",
                         {"fact": "log", "local_id": ", ".join(sorted(my_ids)) or None,
                          "app_version": ", ".join(sorted(v for v in versions if v)) or None,
                          "first_seen": _iso(first), "last_seen": _iso(last), "source": "log", "log_path": log_path,
                          "time_basis": tzs.LOCAL_UNKNOWN,
                          "time_note": "first/last seen read from device-local log times (zone unknown)"}))
    return arts


def parse_teamviewer_connections(text: str, app: dict, platform: str, file: str, log_path: str, limit: int,
                                 direction: str):
    arts = []
    for i, raw in enumerate(text.splitlines(), 1):
        if len(arts) >= limit:
            break
        m = TV_CONN.match(raw)
        if not m:
            continue
        rid, name, s, e, user, ctype, guid = m.groups()
        st = _dtp(s, ("%d-%m-%Y %H:%M:%S",))
        en = _dtp(e, ("%d-%m-%Y %H:%M:%S",)) if e else None
        sts = st.replace(tzinfo=_dt.timezone.utc).timestamp() if st else None
        ets = en.replace(tzinfo=_dt.timezone.utc).timestamp() if en else None
        d = {"direction": direction, "remote_id": rid, "remote_name": name or None, "user": user or None,
             "session_type": (ctype or "").strip().lower().replace(" ", "_") or "control",
             "session_type_raw": ctype or None, "connection_guid": guid or None, "start_ts": _iso(sts),
             "end_ts": _iso(ets), "duration_s": (ets - sts) if sts is not None and ets is not None and ets >= sts
             else None, "source": "log", "raw_line": raw[:500], "log_path": log_path,
             "session_key": session_key(app, rid, sts), **t_utc(s, sts, TV_ASSUMED)}
        arts.append(mk("remote.session", sts, f"{app['name']} {direction} session · {name or rid}", d, app, platform,
                       file, i))
    return arts


# ============================================================================ RustDesk
RD_LOG = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?\s*([+-]\d\d:?\d\d|Z)?\]\s+(\w+)\s+\[([^\]]*)\]\s*"
                    r"(.*)$")
_RD_OPEN = re.compile(r"Connection opened from\s+([\[\]0-9a-fA-F.:]+)", re.I)
_RD_CONNECT = re.compile(r"(?:connecting to|connect to|start (?:new )?connection to)\s*(?:peer\s*)?['\"]?(\d{6,12})",
                         re.I)
_RD_PEER = re.compile(r"(?:peer(?:[_ ]id)?|remote(?:[_ ]id)?|from id)\s*[:=]?\s*['\"]?(\d{6,12})\b", re.I)
_RD_END = re.compile(r"Connection closed|connection (?:lost|ended)|closed by|session (?:closed|ended)", re.I)
_RD_FILE = re.compile(r"(?:receive|recv|write|send|read|download|upload)[_ ]?file|file[_ ]?transfer", re.I)
_RD_PATH = re.compile(r"(?:path|file|name)\s*[:=]\s*['\"]?([^'\",}]{1,400})", re.I)
_RD_LOGIN = re.compile(r"Login (?:from|request from)\s*(.*)", re.I)


def is_rustdesk_log(head: bytes) -> bool:
    s = decode_text(head[:16384])
    return any(RD_LOG.match(ln) for ln in s.splitlines()[:40]) and \
        bool(re.search(r"rustdesk|hbb|src/(?:server|client|rendezvous)", s, re.I))


def _rd_time(tss: str, off: Optional[str]):
    dt = _dtp(tss, ("%Y-%m-%d %H:%M:%S",))
    if dt is None:
        return None, {}
    if off:
        o = 0 if off == "Z" else tzs.parse_offset(off)
        if o is not None:
            ts = (dt - _dt.timedelta(minutes=o)).replace(tzinfo=_dt.timezone.utc).timestamp()
            return ts, tzs.stamp(f"{tss} {off}", None, tzs.UTC)
    return t_local(tss, dt)


def parse_rustdesk_log(text: str, app: dict, platform: str, file: str, log_path: str, limit: int):
    ses = Sessions(app, platform, file, log_path)
    arts: list = []
    first = last = None
    for i, raw in enumerate(text.splitlines(), 1):
        if len(arts) + len(ses.arts) >= limit:
            break
        m = RD_LOG.match(raw)
        if not m:
            continue
        tss, off, lvl, src, msg = m.groups()
        ts, tk = _rd_time(tss, off)
        if ts is not None:
            first = ts if first is None else min(first, ts)
            last = ts if last is None else max(last, ts)
        if (x := _RD_OPEN.search(msg)):
            ip = x.group(1).rstrip(".")
            host, _, port = ip.rpartition(":")
            ses.start(ts, tk, i, raw, direction="incoming", remote_ip=(host or ip).strip("[]"),
                      remote_port=int(port) if port.isdigit() else None)
        elif (x := _RD_CONNECT.search(msg)):
            ses.start(ts, tk, i, raw, direction="outgoing", remote_id=x.group(1))
        elif (x := _RD_LOGIN.search(msg)):
            peer = _RD_PEER.search(msg)
            ses.update(remote_id=peer.group(1) if peer else None, login_raw=x.group(1)[:200])
        elif _RD_END.search(msg):
            ses.end(ts, raw)
        elif _RD_FILE.search(msg):
            p = _RD_PATH.search(msg)
            low = msg.lower()
            direction = "to_this_device" if re.search(r"receive|recv|write|download", low) else \
                "from_this_device" if re.search(r"send|read|upload", low) else "unknown"
            arts.append(transfer(app, platform, file, i, ts, tk, raw, log_path, direction,
                                 p.group(1).strip() if p else None, ses.key(), _status(msg), component=src,
                                 direction_rule="wording of the log line" if direction != "unknown" else None))
        elif (x := _RD_PEER.search(msg)) and ses.cur is not None:
            ses.update(remote_id=x.group(1))
    ses.close()
    arts = ses.arts + arts
    if first is not None:
        arts.append(tool(app, platform, file, "summary", first, "log present",
                         {"fact": "log", "first_seen": _iso(first), "last_seen": _iso(last), "source": "log",
                          "log_path": log_path}))
    return arts


def parse_rustdesk_toml(text: str, app: dict, platform: str, file: str, log_path: str, path: str):
    try:
        import tomllib
        data = tomllib.loads(text)
    except Exception:  # noqa: BLE001 - not TOML after all
        return []
    flat: list = []

    def walk(d, pre=""):
        for k, v in d.items():
            if isinstance(v, dict):
                walk(v, f"{pre}{k}.")
            else:
                flat.append((f"{pre}{k}", v if not isinstance(v, (list, tuple)) else ", ".join(map(str, v))[:200]))
    walk(data)
    facts = config_facts(flat)
    low = path.lower()
    if "/peers/" in low:
        peer = file.rsplit(".", 1)[0]
        info = data.get("info") or {}
        d = {"fact": "known_peer", "remote_id": peer, "remote_user": info.get("username"),
             "remote_hostname": info.get("hostname"), "remote_platform": info.get("platform"),
             "saved_password": "(set)" if data.get("password") else None, "config": facts or None,
             "source": "config", "log_path": log_path,
             "note": "peer file written by RustDesk for a peer this device connected to; no connection time in the "
                     "file (use the file's timestamps)"}
        return [tool(app, platform, file, "peer", None, f"known peer {peer}", d)]
    if not facts:
        return []
    d = {"fact": "configuration", "config": facts, "local_id": data.get("id") or data.get("enc_id") and "(encrypted)",
         "permanent_password_set": True if data.get("password") else None,
         "rendezvous_server": (data.get("options") or {}).get("custom-rendezvous-server"),
         "relay_server": (data.get("options") or {}).get("relay-server"), "source": "config", "log_path": log_path}
    return [tool(app, platform, file, "config", None, f"configuration ({file})", d)]


# ============================================================================ generic app data
_KEYWORDS = re.compile(r"session|connect|remote control|screen ?shar|screen ?capture|mediaprojection|file ?transfer|"
                       r"send file|receive file|upload|download|incoming|unattended|accessibility", re.I)
_TS_ANY = re.compile(r"(\d{4}[-/.]\d\d[-/.]\d\d[ T]\d\d:\d\d:\d\d)")


def parse_generic_log(text: str, app: dict, platform: str, file: str, log_path: str):
    """A text file in a remote app's data folder whose format is not documented: report it (with up to 50 lines
    that mention sessions / transfers, verbatim) as a remote.tool fact - no sessions are claimed."""
    lines = text.splitlines()
    hits, first, last = [], None, None
    for i, ln in enumerate(lines, 1):
        m = _TS_ANY.search(ln)
        if m:
            dt = _dtp(m.group(1).replace("T", " ").replace("/", "-").replace(".", "-"), ("%Y-%m-%d %H:%M:%S",))
            if dt:
                first = dt if first is None else min(first, dt)
                last = dt if last is None else max(last, dt)
        if _KEYWORDS.search(ln) and len(hits) < 50:
            hits.append(f"{i}: {ln.strip()[:300]}")
    if not hits and first is None:
        return []
    ts, tk = t_local(first.isoformat(sep=" ") if first else None, first)
    d = {"fact": "app_log", "lines": len(lines), "keyword_lines": hits or None,
         "first_time_in_log": first.isoformat(sep=" ") if first else None,
         "last_time_in_log": last.isoformat(sep=" ") if last else None, "source": "log", "log_path": log_path,
         "note": "log format not publicly documented: lines are quoted verbatim for the examiner; no session or "
                 "transfer is inferred from them", **tk}
    return [tool(app, platform, file, "log", ts, f"app log ({file})", d)]


def parse_prefs_map(root, app: dict, platform: str, file: str, log_path: str):
    """Android shared_prefs <map>: interesting keys only (secrets as '(set)')."""
    pairs = []
    for el in root:
        k = el.get("name")
        if not k:
            continue
        v = el.get("value") if el.get("value") is not None else (el.text or "")
        pairs.append((k, v))
    facts = config_facts(pairs)
    if not facts:
        return []
    d = {"fact": "preferences", "config": facts, "source": "config", "log_path": log_path}
    return [tool(app, platform, file, "prefs", None, f"preferences ({file})", d)]


def parse_plist_prefs(data: bytes, app: dict, platform: str, file: str, log_path: str):
    try:
        pl = plistlib.loads(data)
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(pl, dict):
        return []
    pairs = []
    for k, v in pl.items():
        if isinstance(v, (bytes, bytearray)):
            v = f"<{len(v)} bytes>"
        elif isinstance(v, (dict, list)):
            v = f"<{type(v).__name__} of {len(v)}>"
        elif isinstance(v, _dt.datetime):
            v = v.isoformat()
        pairs.append((str(k), v))
    facts = config_facts(pairs)
    if not facts:
        return []
    d = {"fact": "preferences", "config": facts, "source": "config", "log_path": log_path}
    return [tool(app, platform, file, "prefs", None, f"preferences ({file})", d)]


_NAME_COLS = ("file_name", "filename", "fileName", "name", "title", "file", "display_name")
_PATH_COLS = ("path", "file_path", "filepath", "filePath", "local_path", "localPath", "save_path", "savePath",
              "src_path", "dst_path", "dest_path", "url", "uri", "file_url")
_TIME_COLS = ("time", "create_time", "createTime", "created", "created_at", "timestamp", "date", "start_time",
              "startTime", "end_time", "finish_time", "update_time", "modified", "ctime", "mtime")
_SIZE_COLS = ("size", "file_size", "fileSize", "total_size", "totalSize", "length", "total")
_DIR_COLS = ("direction", "is_send", "isSend", "send_type", "is_receive", "transfer_type", "trans_type", "from_type",
             "type")
_STATUS_COLS = ("status", "state", "result", "transfer_status")
_TABLE_HINT = re.compile(r"file|transfer|trans|download|upload|record|history|send|recv|receive", re.I)


def _pickcol(have: dict, names) -> Optional[str]:
    for n in names:
        if n.lower() in have:
            return have[n.lower()]
    return None


def parse_generic_db(conn: sqlite3.Connection, tables: set, app: dict, platform: str, file: str, log_path: str,
                     limit: int):
    """Path-gated heuristic for app databases whose schema is not publicly documented (AirDroid, Zoho Assist,
    Splashtop ...): a table that looks like a file-transfer list (name/path + size/time, transfer-ish table name)
    gives remote.file_transfer rows marked ``inferred`` with the column mapping used."""
    from .android._common import unix
    arts: list = []
    mapped: dict = {}
    for t in sorted(tables):
        if len(arts) >= limit or t.startswith("sqlite_") or t in ("android_metadata", "room_master_table"):
            continue
        try:
            have = {r[1].lower(): r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')}
        except sqlite3.Error:
            continue
        nc, pc = _pickcol(have, _NAME_COLS), _pickcol(have, _PATH_COLS)
        tc, sc = _pickcol(have, _TIME_COLS), _pickcol(have, _SIZE_COLS)
        dc, stc = _pickcol(have, _DIR_COLS), _pickcol(have, _STATUS_COLS)
        if not (nc or pc) or not (tc or sc) or not (_TABLE_HINT.search(t) or (pc and sc)):
            continue
        sel = [c for c in (nc, pc, tc, sc, dc, stc) if c]
        mapping = {"file_name": nc, "path": pc, "time": tc, "size": sc, "direction_raw": dc, "status_raw": stc}
        mapped[t] = {k: v for k, v in mapping.items() if v}
        try:
            cur = conn.execute(f'SELECT rowid, {", ".join(chr(34) + c + chr(34) for c in sel)} FROM "{t}" '
                               f'ORDER BY rowid')
        except sqlite3.Error:
            try:
                cur = conn.execute(f'SELECT NULL, {", ".join(chr(34) + c + chr(34) for c in sel)} FROM "{t}"')
            except sqlite3.Error:
                continue
        for row in cur:
            if len(arts) >= limit:
                break
            rid, vals = row[0], dict(zip(sel, row[1:]))
            name = vals.get(nc) if nc else None
            path = vals.get(pc) if pc else None
            if isinstance(name, (bytes, bytearray)) or isinstance(path, (bytes, bytearray)):
                continue
            name = str(name) if name not in (None, "") else _fname(str(path) if path else None)
            if not name:
                continue
            tv = vals.get(tc) if tc else None
            ts = unix(tv) if isinstance(tv, (int, float)) or (isinstance(tv, str) and tv.isdigit()) else None
            size = vals.get(sc) if sc else None
            d = {"direction": "unknown", "direction_raw": vals.get(dc) if dc else None, "file_name": name,
                 "path_as_stored": str(path) if path else None, "size": size if isinstance(size, int) else None,
                 "ts": _iso(ts), "status_raw": vals.get(stc) if stc else None, "status": "unknown",
                 "source": "db", "table": t, "row": rid, "log_path": log_path, "inferred": True,
                 "inference_rule": f"generic table heuristic: table '{t}' of {app['name']} app data with columns "
                                   f"{mapped[t]} read as a file list (schema not publicly documented; verify the "
                                   f"meaning of each column on a test device)",
                 **t_utc(tv, ts, "epoch value read as UTC (Unix time)")}
            arts.append(mk("remote.file_transfer", ts, f"{app['name']}: file record · {name}", d, app, platform,
                           file, f"{t}:{rid}"))
    return arts, mapped


# ============================================================================ Android system indicators
# AppOpsManager op codes (AOSP AppOpsManager.java; the same table ALEAPP appops.py uses, MIT)
APPOPS = {14: "READ_SMS", 15: "WRITE_SMS", 16: "RECEIVE_SMS", 20: "SEND_SMS", 24: "SYSTEM_ALERT_WINDOW",
          25: "ACCESS_NOTIFICATIONS", 26: "CAMERA", 27: "RECORD_AUDIO", 29: "READ_CLIPBOARD", 30: "WRITE_CLIPBOARD",
          46: "PROJECT_MEDIA", 59: "READ_EXTERNAL_STORAGE", 60: "WRITE_EXTERNAL_STORAGE",
          66: "REQUEST_INSTALL_PACKAGES", 73: "BIND_ACCESSIBILITY_SERVICE", 92: "MANAGE_EXTERNAL_STORAGE"}
APPOPS_MODES = {"0": "allowed", "1": "ignored", "2": "errored", "3": "default", "4": "foreground"}
_LEGACY_T = ("tp", "tt", "tfs", "tf", "tb", "tc")


def appops_indicators(root, file: str, log_path: str, limit: int) -> list:
    from .android._common import ms
    arts: list = []
    for pkg in root.iter("pkg"):
        name = pkg.get("n")
        app = app_for_package(name, "android")
        if not app:
            continue
        ops: dict = {}
        for op in pkg.iter("op"):
            try:
                code = int(op.get("n", ""))
            except ValueError:
                continue
            label = APPOPS.get(code)
            if not label:
                continue
            e = ops.setdefault(label, {"code": code, "access": [], "reject": []})
            if op.get("m") is not None:
                e["mode"] = APPOPS_MODES.get(op.get("m"), op.get("m"))
            for st in op.iter("st"):
                if st.get("t"):
                    e["access"].append((ms(st.get("t")), st.get("t"), st.get("d")))
                if st.get("r"):
                    e["reject"].append((ms(st.get("r")), st.get("r")))
            for a in _LEGACY_T:
                if op.get(a):
                    e["access"].append((ms(op.get(a)), op.get(a), op.get("d")))
        if not ops:
            continue
        summary = {}
        for label, e in sorted(ops.items()):
            acc = sorted(t for t, _, _ in e["access"] if t)
            summary[label] = {"mode": e.get("mode"), "last_access": _iso(acc[-1]) if acc else None,
                              "last_reject": _iso(max((t for t, _ in e["reject"] if t), default=None))}
        last = max((t for e in ops.values() for t, _, _ in e["access"] if t), default=None)
        arts.append(tool(app, "android", file, f"appops:{name}", last, f"app-ops permissions of {name}",
                         {"fact": "app_ops", "package": name, "ops": summary, "source": "config",
                          "log_path": log_path, **t_utc(None, last)}))
        for t, raw, dur in e_list(ops.get("PROJECT_MEDIA")):
            if len(arts) >= limit or t is None:
                continue
            dur_s = int(dur) / 1000.0 if dur and str(dur).isdigit() else None
            d = {"direction": "unknown", "session_type": "view", "package": name, "start_ts": _iso(t),
                 "end_ts": _iso(t + dur_s) if dur_s else None, "duration_s": dur_s, "source": "event",
                 "inferred": True, "log_path": log_path,
                 "inference_rule": "app-ops PROJECT_MEDIA (screen capture) access recorded for a remote-access app: "
                                   "the app captured the screen at this time; the record does not name the viewer",
                 "session_key": session_key(app, None, t), **t_utc(raw, t)}
            arts.append(mk("remote.session", t, f"{app['name']}: screen capture (MediaProjection) by {name}", d, app,
                           "android", file, f"appops:{name}:PROJECT_MEDIA:{raw}"))
    return arts


def e_list(e: Optional[dict]) -> list:
    return sorted({(t, raw, dur) for t, raw, dur in (e or {}).get("access", [])}, key=lambda x: (x[0] or 0, x[1]))


def settings_indicators(root, file: str, log_path: str) -> list:
    vals = {s.get("name"): (s.get("value"), s.get("package")) for s in root.iter("setting") if s.get("name")}
    arts = []
    for setting, fact in (("enabled_accessibility_services", "accessibility_service_enabled"),
                          ("enabled_notification_listeners", "notification_listener_enabled"),
                          ("enabled_input_methods", "input_method_enabled")):
        v, setter = vals.get(setting, (None, None))
        for comp in [c for c in (v or "").split(":") if c.strip()]:
            pkg = comp.split("/", 1)[0].strip()
            app = app_for_package(pkg, "android")
            if not app:
                continue
            d = {"fact": fact, "package": pkg, "component": comp.strip(), "setting": setting,
                 "setting_last_written_by": setter, "accessibility_enabled": vals.get("accessibility_enabled",
                                                                                      (None,))[0]
                 if setting == "enabled_accessibility_services" else None, "source": "config", "log_path": log_path,
                 "note": "settings_secure.xml stores no time for a setting; being listed does not show the service "
                         "ran or what it did"}
            arts.append(tool(app, "android", file, f"{setting}:{comp.strip()}", None,
                             f"{fact.replace('_', ' ')} ({comp.strip()})", d))
    return arts


# ============================================================================ derivation from other artifacts
_NOTIF_SESSION = re.compile(r"session|connected|is (?:viewing|controlling)|remote control|screen ?shar|"
                            r"screen ?mirror|support (?:is )?active|recording|cast", re.I)
_BROADCAST = re.compile(r"replaykit|broadcast|screenrecording|screen[_ ]?recording|screensharing|airplay", re.I)


def _ident(d: dict) -> Optional[str]:
    return d.get("package") or d.get("bundle_id") or d.get("identifier") or d.get("source_bundle_id")


def derive_indicators(artifacts: Iterable[dict]) -> list[dict]:
    """remote.tool / remote.session facts from artifacts other decoders already produced for the case:

      phone.app (packages.xml / packages.list / iOS applicationState)  -> remote.tool installed (first install /
                                                                          last update times as recorded)
      app.usage (usage stats, KnowledgeC, Biome, Screen Time)          -> remote.tool usage (first / last / count,
                                                                          up to 100 foreground times)
      app.notification (Android notification history, KnowledgeC/Biome) -> remote.session (inferred) when the
                                                                          notification text states a session, else
                                                                          remote.tool notification facts
      any artifact naming a ReplayKit / broadcast / screen-recording stream -> remote.tool screen-broadcast record
    Deterministic: the output depends only on the input order-independent content (sorted)."""
    tools: dict = {}
    out: list = []
    arts = sorted((a for a in artifacts if isinstance(a, dict)),
                  key=lambda a: (a.get("ts") or 0, a.get("locator") or "", a.get("type") or ""))
    for a in arts:
        d = a.get("data") or {}
        typ = a.get("type")
        ident = _ident(d)
        platform = d.get("platform") or ("ios" if "." in (ident or "") and (a.get("locator") or "").startswith(
            "mobile:ios") else "android")
        app = app_for_package(ident, platform) or app_for_any_id(ident) if ident else None
        if not app:
            stream = str(d.get("stream") or d.get("event_kind") or "")
            if _BROADCAST.search(stream) or (typ in ("app.usage", "phone.event") and
                                             _BROADCAST.search(str(d.get("source_bundle_id") or ""))):
                gen = {"key": "screen_broadcast", "name": "Screen broadcast / recording"}
                out.append(mk("remote.tool", a.get("ts"), f"Screen broadcast/recording record: {stream or ident}",
                              {"fact": "screen_broadcast_record", "stream": stream or None, "bundle_id": ident,
                               "derived_from": a.get("locator"), "derived_type": typ, "source": "event",
                               "inferred": True, "inference_rule": "stream / bundle name mentions ReplayKit, "
                                                                   "broadcast or screen recording",
                               **{k: d[k] for k in ("time_basis", "ts_raw") if k in d}},
                              gen, d.get("platform") or "ios", "derived", a.get("locator") or "?"))
            continue
        k = (app["key"], ident, platform)
        t = tools.setdefault(k, {"installed": [], "usage": [], "notifications": 0, "sources": set()})
        t["sources"].add(a.get("locator") or "")
        if typ == "phone.app":
            t["installed"].append({"first_install": d.get("first_install"), "last_update": d.get("last_update"),
                                   "version": d.get("version_name") or d.get("version_code") or d.get("version"),
                                   "installer": d.get("installer"), "locator": a.get("locator")})
            if a.get("ts"):
                t.setdefault("install_ts", a["ts"])
        elif typ == "app.usage":
            if a.get("ts"):
                t["usage"].append(a["ts"])
        elif typ == "app.notification":
            t["notifications"] += 1
            txt = " ".join(str(d.get(x) or "") for x in ("notification_title", "title", "text", "body", "event"))
            if _NOTIF_SESSION.search(txt) and a.get("ts") is not None:
                out.append(mk("remote.session", a["ts"], f"{app['name']}: notification indicates a session · "
                                                         f"{txt.strip()[:80]}",
                              {"direction": "unknown", "session_type": "control", "start_ts": _iso(a["ts"]),
                               "package": ident, "notification_text": txt.strip()[:500], "source": "event",
                               "inferred": True, "inference_rule": "notification of a remote-access app whose text "
                                                                   "mentions a session / connection / screen sharing",
                               "derived_from": a.get("locator"), "session_key": session_key(app, None, a["ts"]),
                               **{x: d[x] for x in ("time_basis", "ts_raw") if x in d}},
                              app, platform, "derived", a.get("locator") or "?"))
    for (key, ident, platform), t in sorted(tools.items()):
        app = BY_KEY[key]
        us = sorted(t["usage"])
        ts = t.get("install_ts") or (us[0] if us else None)
        d = {"fact": "installed" if t["installed"] else "app_activity", "package": ident,
             "install_records": t["installed"] or None, "first_use": _iso(us[0]) if us else None,
             "last_use": _iso(us[-1]) if us else None, "usage_records": len(us) or None,
             "usage_times": [_iso(x) for x in us[:100]] or None, "notification_records": t["notifications"] or None,
             "derived_from": sorted(x for x in t["sources"] if x)[:50], "source": "event", "time_basis": "utc"}
        out.append(mk("remote.tool", ts, f"{app['name']} present ({ident})", d, app, platform, "derived", ident))
    return out
