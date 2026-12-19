"""AnyDesk (Windows / macOS / Linux): ad.trace, ad_svc.trace, connection_trace.txt, system.conf / service.conf /
user.conf.

Format knowledge (public DFIR research; see docs/validation/remote-access-parsers.md):
* trace line: ``<level> <yyyy-mm-dd hh:mm:ss.mmm> <proc> <pid> <tid> [<n>] <component> - <message>``; times are
  UTC according to published research (Inversecos 2021, MDPI Electronics 13(8):1429 2024) - recorded as
  ``time_basis='utc'`` with ``time_basis_assumed`` so the examiner checks against a known event.
* ``Incoming session request: <name> (<id>)``, ``Logged in from <ip>:<port> on relay ...``, ``Authenticated with
  ...``, ``Remote OS: ...``, ``Session stopped``; file transfer on the SENDING host:
  ``app.prepare_task - Preparing files in '<folder>'`` followed by ``app.local_file_transfer - Preparation of <n>
  files completed (io_ok)``: the folder and file count are logged, NOT the individual file names.
* connection_trace.txt: ``Incoming|Outgoing  <yyyy-mm-dd>, <hh:mm>  <User|Passwd|Token|...>  <remote id>  <local id>``.
* *.conf: ``key=value`` (ad.anynet.id, ad.anynet.alias, ad.anynet.pwd_hash = unattended password set, security
  permission keys). The password hash is never copied into the artifact.
"""
from __future__ import annotations

import re
from typing import Optional

from ..windows._common import Capped
from . import engine
from ._base import T, mk_time, platform_of, rart, session_key, user_of
from .engine import R

APP = "AnyDesk"

PATH_PATTERNS = [
    {"platform": "windows", "glob": "**/AppData/Roaming/AnyDesk/*", "what": "AnyDesk user trace / conf / thumbnails"},
    {"platform": "windows", "glob": "**/AppData/Roaming/AnyDesk/**", "what": "AnyDesk user folder (thumbnails)"},
    {"platform": "windows", "glob": "**/ProgramData/AnyDesk/**", "what": "AnyDesk service trace / conf"},
    {"platform": "windows", "glob": "**/Program Files*/AnyDesk*/**", "what": "AnyDesk installation"},
    {"platform": "windows", "glob": "**/Windows/SysWOW64/config/systemprofile/AppData/Roaming/AnyDesk/**",
     "what": "AnyDesk running as SYSTEM"},
    {"platform": "windows", "glob": "**/Windows/System32/config/systemprofile/AppData/Roaming/AnyDesk/**",
     "what": "AnyDesk running as SYSTEM"},
    {"platform": "macos", "glob": "**/Library/Application Support/AnyDesk/**", "what": "AnyDesk (macOS)"},
    {"platform": "macos", "glob": "/Library/Application Support/AnyDesk/**", "what": "AnyDesk service (macOS)"},
    {"platform": "macos", "glob": "/Applications/AnyDesk.app/Contents/Info.plist", "what": "AnyDesk bundle"},
    {"platform": "linux", "glob": "**/.anydesk/**", "what": "AnyDesk user folder (Linux)"},
    {"platform": "linux", "glob": "/var/log/anydesk.trace", "what": "AnyDesk service trace (Linux)"},
    {"platform": "linux", "glob": "/etc/anydesk/**", "what": "AnyDesk service conf (Linux)"},
]

LINE = re.compile(r"^\s*(?:info|warning|error|debug|trace|fatal)\s+(?P<t>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?"
                  r"\s+\S+\s+\d+\s+\d+\s+(?:\d+\s+)?(?P<msg>\S+\s+-\s+.*)$", re.I)

# unquoted file name (no spaces) or absolute path (spaces allowed) ending in .ext (letter first), then optional
# "(2048 bytes)" / "(size 2048)" / finished-word
_UNQ = (r"(?P<path>(?:[A-Za-z]:[\\/]|[\\/~])[^'\"\r\n]*?\.[A-Za-z][A-Za-z0-9]{0,9}|"
        r"[^'\"\s(\\/]+\.[A-Za-z][A-Za-z0-9]{0,9})"
        r"(?:\s*\((?:size\s*)?(?P<size>\d+)(?:\s*bytes?)?\))?(?:\s+(?:finished|completed|done|started|ok)\b)?\.?\s*$")

PROFILE = engine.Profile(
    app=APP, basis="utc", line_rx=LINE, time_basis_assumed=True, confidence="high",
    basis_note="AnyDesk trace times interpreted as UTC (published DFIR research) - verify against a known event",
    rules=[
        R(r"Incoming session request:\s*(?P<name>.*?)\s*\((?P<rid>\d+)\)", "start", direction="incoming"),
        R(r"Outgoing session request:?\s*(?P<name>.*?)\s*\((?P<rid>\d+)\)", "start", direction="outgoing"),
        R(r"- Connecting to (?:client )?(?P<rid>\d{6,12}|[\w.-]+@ad)\b", "start", direction="outgoing"),
        R(r"Logged in from (?P<ip>[0-9a-fA-F.:]+?):(?P<port>\d+)", "info", opens=True),
        R(r"Accept(?:ing|ed) from (?P<rid>\d+)", "info"),
        R(r"Authenticated with (?P<auth>.+?)\.?$", "info"),
        R(r"Remote OS:\s*(?P<os>.+)", "info"),
        R(r"Remote version:\s*(?P<ver>.+)", "info"),
        R(r"Client-ID:\s*(?P<lid>\d+)", "tool"),
        R(r"\*\s*Version\s+(?P<ver>\d+\.\d+(?:\.\d+)*)", "tool"),
        R(r"Session (?:stopped|closed|finished|terminated)", "end"),
        R(r"Preparing files in\s*['\"\u2018]?(?P<dir>.*?)['\"\u2019]?\.?\s*$", "xfer", xdir="from_this_device",
          note="AnyDesk app.prepare_task: files prepared for sending from this folder (file names not logged)"),
        R(r"(?:Download|Receiv)\w* (?:of )?(?:file )?['\"](?P<path>[^'\"]+)['\"]", "xfer", xdir="to_this_device"),
        R(r"(?:Upload|Send)\w* (?:of )?(?:file )?['\"](?P<path>[^'\"]+)['\"]", "xfer", xdir="from_this_device"),
        # unquoted names ("Received invoice.pdf (2048 bytes)", "Downloading file report.docx"): the name must end in
        # an extension and be the rest of the line (optional size / finished-word), so "Received a request ..." and
        # "Download started" never match. Past tense = the log says it happened -> status completed.
        R(r"\b(?:Received|Downloaded)\s+(?:file\s+)?" + _UNQ, "xfer", xdir="to_this_device", status="completed"),
        R(r"\b(?:Receiv(?:e|ing)|Download(?:ing)?)\s+(?:of\s+)?(?:file\s+)?" + _UNQ, "xfer", xdir="to_this_device"),
        R(r"\b(?:Sent|Uploaded)\s+(?:file\s+)?" + _UNQ, "xfer", xdir="from_this_device", status="completed"),
        R(r"\b(?:Send(?:ing)?|Upload(?:ing)?)\s+(?:of\s+)?(?:file\s+)?" + _UNQ, "xfer", xdir="from_this_device"),
    ])

_PREP_DONE = re.compile(r"Preparation of (\d+) files? completed(?: \((\w+)\))?", re.I)
_CONN = re.compile(r"^(Incoming|Outgoing)\s+(\d{4}-\d\d-\d\d),?\s+(\d\d:\d\d(?::\d\d)?)\s+(\S+)\s+(\d+)(?:\s+(\d+))?",
                   re.I)
AUTH = {"user": "accepted_by_user", "passwd": "password", "password": "password", "token": "token (saved login)",
        "rejected": "rejected", "rej": "rejected"}


def is_trace(name: str, head: bytes) -> bool:
    low = name.lower()
    if low in ("ad.trace", "ad_svc.trace", "anydesk.trace") or re.fullmatch(r"ad(_svc)?\.trace(\.old|\.\d+)?", low):
        return True
    h = head[:8192]
    if b"\x00" in h[:200]:
        try:
            h = h.decode("utf-16-le", "ignore").encode()
        except Exception:  # noqa: BLE001
            pass
    return low.endswith(".trace") and (b"anydesk" in h.lower() or LINE.match(h.split(b"\n", 1)[0].decode(
        "utf-8", "ignore")) is not None)


def parse_trace(text: str, name: str, path: str, limit: int) -> dict:
    plat = platform_of(path, "windows")
    r = engine.run(PROFILE, text, name, path, plat, limit)
    lines = text.splitlines()
    for a in r["artifacts"]:
        d = a["data"]
        if a["type"] == "remote.file_transfer" and d.get("folder"):
            for j in range(d["line"], min(len(lines), d["line"] + 60)):
                m = _PREP_DONE.search(lines[j])
                if m:
                    d["files_count"] = m.group(1)
                    if m.group(2):
                        d["status"] = "completed" if m.group(2).lower() == "io_ok" else "failed"
                        d["status_recorded"] = m.group(2)
                    break
    return r


def parse_connection_trace(text: str, name: str, path: str, limit: int) -> Optional[dict]:
    arts = Capped(limit)
    plat = platform_of(path, "windows")
    for i, line in enumerate(text.splitlines()):
        m = _CONN.match(line.strip())
        if not m:
            continue
        direction, day, hm, auth, rid, lid = m.groups()
        t: Optional[T] = mk_time(f"{day} {hm}" + (":00" if len(hm) == 5 else ""), "%Y-%m-%d %H:%M:%S", "utc")
        if t is None:
            continue
        d = {"app": APP, "platform": plat, "direction": direction.lower(), "remote_id": rid, "local_id": lid,
             "auth": AUTH.get(auth.lower(), auth), "auth_recorded": auth, "start_ts": t.iso,
             "start_recorded": f"{day}, {hm}", "time_basis": "utc", "time_basis_assumed": True,
             "time_basis_note": "connection_trace times interpreted as UTC (published research) - verify; minute "
                                "precision", "source": "log", "raw_line": line.strip()[:500], "log_path": path or name,
             "line": i + 1, "session_key": session_key(APP, rid, t), "parser_confidence": "high",
             "user": user_of(path)}
        arts.add(rart("remote.session", t.epoch, f"AnyDesk {direction.lower()} session: {rid} ({auth})", d, APP, name,
                      i + 1))
    if not arts.items:
        return None
    return {"artifacts": arts.items, "entities": [], "stats": {"sessions": len(arts.items)}}


def is_conf(name: str, path: str) -> bool:
    low = name.lower()
    return low in ("system.conf", "service.conf", "user.conf") and "anydesk" in (path or "").lower()


SECURITY_KEYS = re.compile(r"^ad\.(security\.|features\.|anynet\.(id|alias|pwd_hash|pwd_salt)|roster)|file|clip|"
                           r"unattended|interactive|permission|accept", re.I)


def parse_conf(text: str, name: str, path: str) -> Optional[dict]:
    kv = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith(("#", ";")):
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    if not any(k.startswith("ad.") for k in kv):
        return None
    pw_set = bool(kv.get("ad.anynet.pwd_hash") or kv.get("ad.security.unattended_pwd_hash"))
    facts = {}
    for k, v in kv.items():
        if SECURITY_KEYS.search(k) and "hash" not in k and "salt" not in k and "pwd" not in k and "token" not in k \
                and "cert" not in k and "priv" not in k:
            facts[k] = v[:300]
    d = {"app": APP, "platform": platform_of(path, "windows"), "kind": "config", "config_file": path or name,
         "local_id": kv.get("ad.anynet.id"), "alias": kv.get("ad.anynet.alias"),
         "unattended_password_set": True if pw_set else None,
         "settings": dict(list(facts.items())[:80]) or None, "source": "config", "user": user_of(path),
         "note": "password hashes / salts / tokens are not copied into the case"}
    if not (d["local_id"] or d["alias"] or pw_set or facts):
        return None
    title = f"AnyDesk configuration ({name})" + (f": ID {d['local_id']}" if d["local_id"] else "") + \
        (f", alias {d['alias']}" if d["alias"] else "") + (", unattended-access password SET" if pw_set else "")
    return {"artifacts": [rart("remote.tool", None, title, d, APP, name, "conf")], "entities": [], "stats": {}}
