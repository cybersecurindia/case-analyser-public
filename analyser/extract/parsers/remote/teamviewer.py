"""TeamViewer (Windows / macOS / Linux): TeamViewer<NN>_Logfile.log (+ _OLD), Connections_incoming.txt,
Connections.txt, QuickSupport logs; registry ClientID / version via registry_hooks.

Format knowledge (public DFIR sources; see docs/validation/remote-access-parsers.md):
* log line ``yyyy/mm/dd hh:mm:ss.mmm  <pid> <tid> <ctx> <message>`` in LOCAL time. The block written at every
  start (``Start: yyyy/mm/dd hh:mm:ss.mmm (UTC+5:30:00)``, ``Version: ...``, ``ID: ...``) states the offset; when
  every block in the file states the same offset the basis is ``local:UTC+05:30`` (else ``local:unknown``).
* participants ``CPersistentParticipantManager::AddParticipant: [<id>,<n>], type=<n>, name=<name>``,
  ``punch received a=<ip>:<port>``; file transfer lines ``Write file <path>`` (file written on THIS device),
  ``Send file <path>`` (file read and sent from this device), ``Download from "<remote>" to "<local>"``
  (RULER project; TeamViewer community threads).
* Connections_incoming.txt / Connections.txt: tab separated ``<id> <name> <start dd-mm-yyyy hh:mm:ss> <end>
  <local user> <type> <session GUID>``; times interpreted as UTC (assumed, flagged).
"""
from __future__ import annotations

import re
from typing import Optional

from ..windows._common import Capped
from . import engine
from ._base import mk_time, platform_of, rart, session_key
from .engine import R

APP = "TeamViewer"

PATH_PATTERNS = [
    {"platform": "windows", "glob": "**/Program Files*/TeamViewer/*.txt", "what": "TeamViewer connection lists"},
    {"platform": "windows", "glob": "**/Program Files*/TeamViewer/*.log", "what": "TeamViewer service logs"},
    {"platform": "windows", "glob": "**/AppData/Roaming/TeamViewer/**", "what": "TeamViewer user logs / Connections.txt"},
    {"platform": "windows", "glob": "**/AppData/Local/TeamViewer/**", "what": "TeamViewer user data"},
    {"platform": "windows", "glob": "**/AppData/Local/Temp/TeamViewer/**", "what": "TeamViewer QuickSupport logs"},
    {"platform": "windows", "glob": "**/ProgramData/TeamViewer/**", "what": "TeamViewer data"},
    {"platform": "macos", "glob": "**/Library/Logs/TeamViewer/**", "what": "TeamViewer logs (macOS)"},
    {"platform": "macos", "glob": "/Library/Logs/TeamViewer/**", "what": "TeamViewer service logs (macOS)"},
    {"platform": "macos", "glob": "**/Library/Application Support/TeamViewer/**", "what": "TeamViewer (macOS)"},
    {"platform": "macos", "glob": "**/Library/Preferences/com.teamviewer.*.plist", "what": "TeamViewer prefs"},
    {"platform": "linux", "glob": "/opt/teamviewer/logfiles/**", "what": "TeamViewer logs (Linux)"},
    {"platform": "linux", "glob": "/var/log/teamviewer*/**", "what": "TeamViewer logs (Linux)"},
    {"platform": "linux", "glob": "**/.local/share/teamviewer*/**", "what": "TeamViewer user data (Linux)"},
    {"platform": "linux", "glob": "**/.config/teamviewer/**", "what": "TeamViewer config (Linux)"},
]

LINE = re.compile(r"^(?P<t>\d{4}/\d\d/\d\d \d\d:\d\d:\d\d)(?:\.\d+)?\s+\d+\s+\d+\s+\S+\s+(?P<msg>.*)$")
_START = re.compile(r"^Start:\s+\d{4}/\d\d/\d\d \d\d:\d\d:\d\d\S*\s*\(UTC\s*([+-])\s*(\d{1,2}):(\d\d)(?::\d\d)?\)",
                    re.M)
_HDR_VER = re.compile(r"^Version:\s+(\d+\.\d+[\w.]*)", re.M)
_HDR_ID = re.compile(r"^ID:\s+(\d{6,12})\b", re.M)

RULES = [
    R(r"Session to (?P<rid>\d+) ended|SessionTerminate|\bsession (?:has )?ended\b", "end"),
    R(r"CPersistentParticipantManager::AddParticipant:\s*\[(?P<rid>\d+),[^\]]*\],\s*type=\d+,\s*name=(?P<name>.*)",
      "info", opens=True),
    R(r"\bincoming (?:session|connection)\b(?:.*?\b(?P<rid>\d{9,10})\b)?", "start", direction="incoming"),
    R(r"\b(?:Connecting|Connection) to (?:partner |ID )?(?P<rid>\d{9,10})\b", "start", direction="outgoing"),
    R(r"punch received a=(?P<ip>[\d.]+):(?P<port>\d+)", "info"),
    R(r"\bWrite file\s+\"?(?P<path>[^\"\r\n]+?)\"?\s*$", "xfer", xdir="to_this_device",
      note="TeamViewer 'Write file': file written on this device by the file-transfer service"),
    R(r"\bSend file\s+\"?(?P<path>[^\"\r\n]+?)\"?\s*$", "xfer", xdir="from_this_device",
      note="TeamViewer 'Send file': file read and sent from this device"),
    R(r"\bDownload from\s+\"?(?P<src>.+?)\"?\s+to\s+\"?(?P<dst>.+?)\"?\s*$", "xfer", xdir="to_this_device"),
    R(r"\bUpload from\s+\"?(?P<src>.+?)\"?\s+to\s+\"?(?P<dst>.+?)\"?\s*$", "xfer", xdir="from_this_device"),
    R(r"\bReceiv(?:e|ed|ing) file\s+\"?(?P<path>[^\"\r\n]+?)\"?\s*$", "xfer", xdir="to_this_device"),
    R(r"\bTransmit(?:ting|ted)? file\s+\"?(?P<path>[^\"\r\n]+?)\"?\s*$", "xfer", xdir="from_this_device"),
]


def is_log(name: str, head: bytes) -> bool:
    low = name.lower()
    if re.match(r"^teamviewer\d*_logfile(_old)?\.log$", low) or re.match(r"^teamviewer.*logfile.*\.log$", low) or \
            re.match(r"^tv_?quicksupport.*\.log$|^teamviewerqs.*\.log$", low):
        return True
    h = head[:8192].decode("utf-8", "ignore")
    return low.endswith(".log") and "teamviewer" in h.lower() and (
        any(LINE.match(x) for x in h.splitlines()[:60]) or re.search(r"^Start:\s+\d{4}/", h, re.M) is not None)


def parse_log(text: str, name: str, path: str, limit: int) -> dict:
    offs = {f"UTC{s}{int(h):02d}:{m}" for s, h, m in _START.findall(text[:50_000_000])}
    basis = f"local:{offs.pop()}" if len(offs) == 1 else "local:unknown"
    note = ("local time; the log's start block states " + basis[6:]) if basis != "local:unknown" else \
        ("local time; offset not stated or the file holds blocks with different offsets" if offs else
         "local time; offset not stated in the log")
    p = engine.Profile(app=APP, basis=basis, line_rx=LINE, time_fmt="%Y/%m/%d %H:%M:%S", rules=RULES,
                       confidence="medium", basis_note=note)
    r = engine.run(p, text, name, path, platform_of(path, "windows"), limit)
    ver, lid = _HDR_VER.search(text), _HDR_ID.search(text)
    for a in r["artifacts"]:
        if a["type"] == "remote.tool":
            if ver:
                a["data"].setdefault("version", ver.group(1))
            if lid:
                a["data"].setdefault("local_id", lid.group(1))
    if (ver or lid) and not any(a["type"] == "remote.tool" for a in r["artifacts"]):
        r["artifacts"].append(rart("remote.tool", None, f"TeamViewer present (log {name})"
                                   + (f", ID {lid.group(1)}" if lid else ""),
                                   {"app": APP, "platform": platform_of(path, "windows"), "kind": "log_evidence",
                                    "install_evidence": path or name, "version": ver.group(1) if ver else None,
                                    "local_id": lid.group(1) if lid else None, "source": "log"}, APP, name, "tool"))
    return r


_CONN = re.compile(r"^(\d{6,12})\t([^\t]*)\t(\d\d-\d\d-\d{4} \d\d:\d\d:\d\d)\t(\d\d-\d\d-\d{4} \d\d:\d\d:\d\d)?\t?"
                   r"([^\t]*)\t?([^\t]*)\t?([^\t]*)")
STYPE = {"remotecontrol": "control", "filetransfer": "file_transfer", "vpn": "vpn", "meeting": "meeting",
         "presentation": "view"}


def is_connections(name: str) -> bool:
    return name.lower() in ("connections_incoming.txt", "connections.txt")


def parse_connections(text: str, name: str, path: str, limit: int) -> Optional[dict]:
    arts = Capped(limit)
    incoming = "incoming" in name.lower()
    plat = platform_of(path, "windows")
    for i, line in enumerate(text.splitlines()):
        m = _CONN.match(line.rstrip("\r\n"))
        if not m:
            continue
        rid, rname, start, end, user, ctype, sid = m.groups()
        st = mk_time(start, "%d-%m-%Y %H:%M:%S", "utc")
        if st is None:
            continue
        en = mk_time(end, "%d-%m-%Y %H:%M:%S", "utc") if end else None
        d = {"app": APP, "platform": plat, "direction": "incoming" if incoming else "outgoing", "remote_id": rid,
             "remote_name": rname, "user": user, "session_type": STYPE.get((ctype or "").lower(), ctype or None),
             "session_type_recorded": ctype, "vendor_session_id": sid, "start_ts": st.iso, "start_recorded": start,
             "end_ts": en.iso if en else None, "end_recorded": end, "time_basis": "utc", "time_basis_assumed": True,
             "time_basis_note": "Connections*.txt times interpreted as UTC (assumed) - verify against a known event",
             "duration_s": int(en.epoch - st.epoch) if en and 0 <= en.epoch - st.epoch < 30 * 86400 else None,
             "source": "log", "raw_line": line.strip()[:500], "log_path": path or name, "line": i + 1,
             "session_key": session_key(APP, rid, st), "parser_confidence": "high"}
        arts.add(rart("remote.session", st.epoch, f"TeamViewer {d['direction']} {ctype or 'session'}: {rid}"
                      + (f" ({rname})" if rname else ""), d, APP, name, i + 1))
    if not arts.items:
        return None
    return {"artifacts": arts.items, "entities": [], "stats": {"sessions": len(arts.items)}}


def add_registry(h, c) -> None:
    """SOFTWARE\\TeamViewer (and WOW6432Node): ClientID, Version, InstallationDirectory -> remote.tool."""
    for base in ("TeamViewer", "WOW6432Node\\TeamViewer"):
        k = h.root.get(base)
        if k is None:
            continue
        v = {x.name: x.value for x in k.values()}
        cid = v.get("ClientID")
        d = {"app": APP, "platform": "windows", "kind": "registry", "local_id": str(cid) if cid else None,
             "version": v.get("Version") if isinstance(v.get("Version"), str) else None,
             "install_path": v.get("InstallationDirectory") if isinstance(v.get("InstallationDirectory"), str) else None,
             "source": "config", "key_last_written": None}
        if not (d["local_id"] or d["version"] or d["install_path"]):
            continue
        c.add("remote.tool", k.last_written, "TeamViewer installed (registry)" + (f": ID {cid}" if cid else ""),
              {**{kk: vv for kk, vv in d.items() if vv not in (None, "")}, "ts_basis": "key last written"}, base)
