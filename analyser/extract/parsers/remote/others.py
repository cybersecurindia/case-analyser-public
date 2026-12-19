"""Remote tools other than AnyDesk / TeamViewer / RDP: UltraViewer, RustDesk, HopToDesk, Splashtop, ScreenConnect
(client logs), AnyViewer, Ammyy Admin, AeroAdmin, Supremo, Radmin, RealVNC, TightVNC, UltraVNC, TigerVNC, Chrome
Remote Desktop (Linux/macOS host logs), Zoho Assist, LogMeIn, Quick Assist, AirDroid desktop client.

Each app is an ``AppSpec``: where its files live (path regex + file-name regex: the evidence path decides which app a
log belongs to), an optional CONTENT check (line format / product string - tried first), and the engine ``Profile``
that reads it. Line formats are only partly documented in public sources: every profile states its confidence
(docs/validation/remote-access-parsers.md lists what is established and what is a best-effort keyword reading).
Generic rules only fire on files already attributed to the app.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from . import engine
from ._base import platform_of, rart, user_of
from .engine import R

# ------------------------------------------------------------------ generic rules (used by low-confidence profiles)
GENERIC_RULES = [
    R(r"\b(?:session|connection) (?:closed|ended|terminated|finished|stopped|lost)\b|\bdisconnected\b|"
      r"\bclient (?:disconnected|gone|left)\b|\bend (?:of )?session\b", "end"),
    R(r"\b(?:incoming|inbound) (?:connection|session|request|call)\b|\bconnection (?:accepted|received|established) "
      r"from\b|\bclient connected\b|\bconnected from\b|\bnew connection from\b|\baccepted connection from\b|"
      r"\bremote (?:user|client) connected\b", "start", direction="incoming"),
    R(r"\b(?:outgoing|outbound) (?:connection|session)\b|\bconnecting to\b|\bconnected to (?:partner|remote|id|host)\b",
      "start", direction="outgoing"),
    R(r"\b(?:authenticated|authentication (?:succeeded|successful|ok)|password accepted|access granted)\b"
      r"(?: (?:as|with|for) (?P<user>[\w\\ .@-]{1,64}))?", "info", auth="password"),
    R(r"\b(?:access denied|authentication failed|wrong password|connection rejected|rejected)\b", "info",
      auth="rejected"),
]


def P(app: str, rules=None, confidence="low", **kw) -> engine.Profile:
    return engine.Profile(app=app, rules=(rules or []) + GENERIC_RULES, confidence=confidence, scan_ids=True, **kw)


# ------------------------------------------------------------------ per-app line formats
RUSTDESK_LINE = re.compile(r"^\[(?P<t>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?\s*(?P<tz>[+-]\d\d:\d\d)?\]\s+"
                           r"(?:TRACE|DEBUG|INFO|WARN|ERROR)\s+\[[^\]]*\]\s+(?P<msg>.*)$")
RUSTDESK_RULES = [
    R(r"#?\d*\s*Connection opened from (?P<ip>\[[^\]]+\]|[^\s\[\]]+?):(?P<port>\d+)", "start", direction="incoming"),
    R(r"#?\d*\s*Connection closed\b", "end"),
    R(r"\bconnection loop exited\b", "end"),
    R(r"Permanent password accepted", "info", auth="password"),
    R(r"\bLogin request\b.*?\b(?P<rid>\d{8,12})\b", "info"),
    R(r"\b(?:Connecting to|connect to) (?:peer )?(?P<rid>\d{8,12})\b", "start", direction="outgoing"),
    R(r"\"path\"\s*:\s*\"(?P<path>(?:[^\"\\]|\\.)+)\"", "xfer",
      note="RustDesk file-transfer log record (JSON 'path'); direction not stated in the record"),
]
REALVNC_LINE = re.compile(r"^(?:<\d+>\s*)?(?P<t>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(?P<tz>Z|[+-]\d\d:?\d\d)?\s+"
                          r"(?:\S+\s+)?(?P<msg>\S+?(?:\[\d+\])?:\s+.*)$")
REALVNC_RULES = [
    R(r"Connections: connected: (?P<ip>[\da-fA-F.:\[\]]+?)::(?P<port>\d+)", "start", direction="incoming"),
    R(r"Connections: authenticated: (?P<ip>[\da-fA-F.:\[\]]+?)::(?P<port>\d+),?\s*as\s*(?P<user>[^(\r\n]+?)\s*(?:\(|$)",
      "info", auth="password"),
    R(r"Connections: disconnected: ", "end"),
    R(r"Connections: (?:rejected|connection rejected)", "info", auth="rejected"),
]
SPLASHTOP_RULES = [
    R(r"OnUploadRequest", "xfer", xdir="to_this_device",
      note="Splashtop 'OnUploadRequest': a file pushed from the technician TO this computer (published DFIR notes)"),
    R(r"OnDownloadRequest|\bDownloadRequest", "xfer", xdir="from_this_device",
      note="Splashtop 'DownloadRequest': a file pulled FROM this computer (published DFIR notes)"),
    R(r"\bSession(?:Start|\s+start(?:ed)?)\b|OnSessionStart|\bclient connected\b", "start", direction="incoming"),
    R(r"\bSession(?:Stop|End|\s+(?:stop|stopped|end|ended))\b|OnSessionStop", "end"),
]


def _strip_tight(line: str) -> str:
    return re.sub(r"^\[\s*\d+/\s*\d+\]\s*", "", line)


def _strip_html(line: str) -> str:
    return re.sub(r"<[^>]+>", " ", line).replace("&nbsp;", " ").strip()


@dataclass
class AppSpec:
    app: str
    dir_rx: re.Pattern                 # evidence path (lower-case, '/' separators) must match
    name_rx: re.Pattern                # file name (lower-case)
    profile: engine.Profile
    content_rx: Optional[re.Pattern] = None   # when set and found in the head -> recognised by content
    patterns: tuple = ()


def _rx(s: str) -> re.Pattern:
    return re.compile(s, re.I)


LOGNAME = _rx(r"\.(log|txt|htm|html|trace)(\.\d+|\.old|\.bak)?$|^log\d*$|\.log\.\d+$")

SPECS = [
    AppSpec("RustDesk", _rx(r"/rustdesk/|/logs/rustdesk/|/library/logs/rustdesk/"), _rx(r"\.log(\.\d+)?$"),
            engine.Profile(app="RustDesk", line_rx=RUSTDESK_LINE, rules=RUSTDESK_RULES, confidence="medium",
                           basis_note="RustDesk (flexi_logger) lines carry the UTC offset; converted to UTC"),
            content_rx=re.compile(r"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+ [+-]\d\d:\d\d\] (?:INFO|DEBUG|WARN|ERROR)"
                                  r" \[src[\\/]", re.M),
            patterns=(("windows", "**/AppData/Roaming/RustDesk/**"), ("windows", "**/ProgramData/RustDesk/**"),
                      ("windows", "**/Windows/ServiceProfiles/LocalService/AppData/Roaming/RustDesk/**"),
                      ("macos", "**/Library/Logs/RustDesk/**"), ("macos", "**/Library/Preferences/com.carriez.RustDesk/**"),
                      ("linux", "**/.local/share/logs/RustDesk/**"), ("linux", "**/.config/rustdesk/**"),
                      ("linux", "/root/.config/rustdesk/**"))),
    AppSpec("HopToDesk", _rx(r"/hoptodesk/|/logs/hoptodesk/"), _rx(r"\.log(\.\d+)?$"),
            engine.Profile(app="HopToDesk", line_rx=RUSTDESK_LINE, rules=RUSTDESK_RULES, confidence="low",
                           basis_note="HopToDesk is a RustDesk fork; RustDesk line format assumed"),
            patterns=(("windows", "**/AppData/Roaming/HopToDesk/**"), ("macos", "**/Library/Logs/HopToDesk/**"),
                      ("linux", "**/.local/share/logs/HopToDesk/**"), ("linux", "**/.config/hoptodesk/**"))),
    AppSpec("UltraViewer", _rx(r"/ultraviewer/"), LOGNAME, P("UltraViewer"),
            patterns=(("windows", "**/AppData/Roaming/UltraViewer/**"), ("windows", "**/Program Files*/UltraViewer/**"),
                      ("windows", "**/ProgramData/UltraViewer/**"))),
    AppSpec("Splashtop", _rx(r"/splashtop/"), _rx(r"^(splog|ftclog|sessionlog|sr\w*log)[^/]*\.txt$|\.log$|log\.txt$"),
            P("Splashtop", SPLASHTOP_RULES),
            patterns=(("windows", "**/Program Files*/Splashtop/Splashtop Remote/Server/log/**"),
                      ("windows", "**/ProgramData/Splashtop/Temp/log/**"), ("windows", "**/ProgramData/Splashtop/**"),
                      ("macos", "/Library/Logs/Splashtop*/**"), ("macos", "**/Library/Logs/Splashtop*/**"))),
    AppSpec("ScreenConnect", _rx(r"/screenconnect[^/]*/|/connectwise control[^/]*/"), LOGNAME, P("ScreenConnect"),
            patterns=(("windows", "**/Program Files*/ScreenConnect Client*/**"),
                      ("windows", "**/AppData/Local/Apps/2.0/**/*screenconnect*"),
                      ("windows", "**/ProgramData/ScreenConnect Client*/**"),
                      ("windows", "**/Program Files*/ScreenConnect/App_Data/**"),
                      ("macos", "/opt/connectwisecontrol-*/**"), ("linux", "/opt/screenconnect-*/**"),
                      ("linux", "/opt/connectwisecontrol-*/**"))),
    AppSpec("AnyViewer", _rx(r"/anyviewer/"), LOGNAME, P("AnyViewer"),
            patterns=(("windows", "**/Program Files*/AnyViewer/**"), ("windows", "**/ProgramData/AnyViewer/**"),
                      ("windows", "**/AppData/Roaming/AnyViewer/**"), ("windows", "**/AppData/Local/AnyViewer/**"))),
    AppSpec("Ammyy Admin", _rx(r"/ammyy/"), _rx(r"\.(log|txt)$|^access\.log"), P("Ammyy Admin"),
            patterns=(("windows", "**/ProgramData/AMMYY/**"), ("windows", "**/AppData/Roaming/AMMYY/**"))),
    AppSpec("AeroAdmin", _rx(r"/aeroadmin/"), LOGNAME, P("AeroAdmin"),
            patterns=(("windows", "**/ProgramData/AeroAdmin/**"), ("windows", "**/AppData/Roaming/AeroAdmin/**"))),
    AppSpec("Supremo", _rx(r"/supremo[^/]*/"), LOGNAME, P("Supremo"),
            patterns=(("windows", "**/ProgramData/SupremoRemoteDesktop/**"), ("windows", "**/AppData/Roaming/Supremo*/**"),
                      ("windows", "**/Program Files*/Supremo*/**"))),
    AppSpec("Radmin", _rx(r"/rserver3\d*/|/radmin[^/]*/"), _rx(r"^radm_log\.htm$|\.log$|\.txt$"),
            P("Radmin", decode_line=_strip_html),
            patterns=(("windows", "**/Windows/SysWOW64/rserver30/*"), ("windows", "**/Windows/System32/rserver30/*"),
                      ("windows", "**/Program Files*/Radmin*/**"))),
    AppSpec("RealVNC", _rx(r"/realvnc|/\.vnc/|/vnc/"), _rx(r"^vnc(server|viewer)[^/]*\.log(\.bak|\.\d+)?$|\.log$"),
            engine.Profile(app="RealVNC", line_rx=REALVNC_LINE, rules=REALVNC_RULES, confidence="medium",
                           scan_ids=False,
                           basis_note="RealVNC log time carries 'Z' / offset when written by VNC Server 6+"),
            content_rx=re.compile(r"vncserver\S*:\s+Connections: |VNC Server|RealVNC"),
            patterns=(("windows", "**/ProgramData/RealVNC-Service/**"), ("windows", "**/AppData/Local/RealVNC/**"),
                      ("windows", "**/AppData/Roaming/RealVNC/**"), ("macos", "/Library/Logs/vncserver*.log"),
                      ("macos", "**/Library/Logs/vnc*.log"), ("linux", "/var/log/vncserver*.log*"),
                      ("linux", "**/.vnc/*.log"), ("linux", "/root/.vnc/*.log"))),
    AppSpec("TightVNC", _rx(r"/tightvnc/"), _rx(r"\.log(\.\d+)?$"), P("TightVNC", decode_line=_strip_tight),
            patterns=(("windows", "**/ProgramData/TightVNC/Server/Logs/**"), ("windows", "**/AppData/Roaming/TightVNC/**"),
                      ("windows", "**/Program Files*/TightVNC/**"))),
    AppSpec("UltraVNC", _rx(r"/ultravnc/|/uvnc[^/]*/"), _rx(r"^(mslogon|winvnc|connections?)[^/]*\.(log|txt)$|\.log$"),
            P("UltraVNC"),
            patterns=(("windows", "**/Program Files*/uvnc bvba/UltraVNC/*"), ("windows", "**/Program Files*/UltraVNC/*"),
                      ("windows", "**/ProgramData/UltraVNC/**"))),
    AppSpec("TigerVNC", _rx(r"/\.vnc/|/tigervnc/"), _rx(r"\.log$"), P("TigerVNC"),
            patterns=(("linux", "**/.vnc/*.log"), ("linux", "**/.config/tigervnc/**"))),
    AppSpec("Chrome Remote Desktop", _rx(r"/chrome-remote-desktop|/chromoting|/chromeremotedesktop"),
            _rx(r"\.log$|^chrome_remote_desktop_[^/]*$|\.txt$"),
            P("Chrome Remote Desktop", [
                R(r"Client connected:\s*(?P<rid>\S+)", "start", direction="incoming"),
                R(r"Channel IP for client:\s*\S+\s+ip='(?P<ip>[^']+?)(?::(?P<port>\d+))?'", "info"),
                R(r"Client disconnected:", "end"),
                R(r"Access denied for client:\s*(?P<rid>\S+)", "info", auth="access_denied", opens=True)],
              confidence="medium"),
            content_rx=re.compile(r"Client connected: |Channel IP for client: |Host started for user: "),
            patterns=(("windows", "**/Program Files*/Google/Chrome Remote Desktop/**"),
                      ("macos", "/Library/PrivilegedHelperTools/org.chromium.chromoting*"),
                      ("macos", "/var/log/org.chromium.chromoting.log"), ("linux", "/opt/google/chrome-remote-desktop/**"),
                      ("linux", "/tmp/chrome_remote_desktop_*"), ("linux", "**/.config/chrome-remote-desktop/**"))),
    AppSpec("Zoho Assist", _rx(r"/zoho[^/]*/|/zohomeeting/|/zoho assist/"), LOGNAME, P("Zoho Assist"),
            patterns=(("windows", "**/ProgramData/ZohoMeeting/**"), ("windows", "**/AppData/Local/ZohoMeeting/**"),
                      ("windows", "**/Program Files*/ZohoMeeting/**"), ("windows", "**/AppData/Local/Zoho Assist/**"),
                      ("macos", "**/Library/Logs/ZohoAssist*/**"))),
    AppSpec("LogMeIn", _rx(r"/logmein[^/]*/"), LOGNAME, P("LogMeIn"),
            patterns=(("windows", "**/ProgramData/LogMeIn/**"), ("windows", "**/AppData/Local/LogMeIn*/**"),
                      ("windows", "**/Program Files*/LogMeIn*/**"), ("macos", "/Library/Logs/LogMeIn*/**"))),
    AppSpec("AirDroid", _rx(r"/airdroid[^/]*/"), LOGNAME, P("AirDroid"),
            patterns=(("windows", "**/AppData/Roaming/AirDroid*/**"), ("windows", "**/AppData/Local/AirDroid*/**"),
                      ("windows", "**/Documents/AirDroid/**"), ("macos", "**/Library/Application Support/AirDroid*/**"),
                      ("macos", "**/Library/Logs/AirDroid*/**"))),
    AppSpec("Quick Assist", _rx(r"/microsoftcorporationii\.quickassist_[^/]*/"), LOGNAME, P("Quick Assist"),
            patterns=(("windows", "**/AppData/Local/Packages/MicrosoftCorporationII.QuickAssist_*/**"),
                      ("windows", "**/Program Files/WindowsApps/MicrosoftCorporationII.QuickAssist_*/AppxManifest.xml"))),
]

PATH_PATTERNS = [{"platform": pl, "glob": g, "what": f"{s.app} files"} for s in SPECS for pl, g in s.patterns]


def spec_for(path: str, name: str, head_text: str) -> Optional[AppSpec]:
    p = (path or "").replace("\\", "/").lower()
    low = name.lower()
    for s in SPECS:      # content + evidence folder
        if s.content_rx is not None and s.content_rx.search(head_text) and s.dir_rx.search(p):
            return s
    for s in SPECS:      # evidence folder + file name
        if s.dir_rx.search(p) and s.name_rx.search(low):
            return s
    for s in SPECS:      # content + file name (logs copied out of their folder)
        if s.content_rx is not None and s.content_rx.search(head_text) and s.name_rx.search(low):
            return s
    return None


def path_candidate(path: str, name: str) -> bool:
    p = (path or "").replace("\\", "/").lower()
    low = name.lower()
    return any(s.dir_rx.search(p) and s.name_rx.search(low) for s in SPECS) or is_rustdesk_toml(path, name) or \
        is_vnc_config(path, name)


def parse_log(spec: AppSpec, text: str, name: str, path: str, limit: int) -> dict:
    return engine.run(spec.profile, text, name, path, platform_of(path, "windows"), limit)


# ------------------------------------------------------------------ RustDesk / HopToDesk configuration (TOML)
def is_rustdesk_toml(path: str, name: str) -> bool:
    p = (path or "").replace("\\", "/").lower()
    return name.lower().endswith(".toml") and ("rustdesk" in p or "hoptodesk" in p)


SECRET_KEYS = re.compile(r"pass|pwd|salt|key|token|secret|enc_|hash", re.I)


def parse_rustdesk_toml(text: str, name: str, path: str) -> Optional[dict]:
    try:
        import tomllib
        cfg = tomllib.loads(text)
    except Exception:  # noqa: BLE001
        return None
    app = "HopToDesk" if "hoptodesk" in (path or "").lower() else "RustDesk"
    plat = platform_of(path, "windows")
    p = (path or "").replace("\\", "/").lower()
    if "/peers/" in p:
        # one file per remote peer this installation connected TO: file name = peer id
        rid = re.sub(r"\.toml$", "", name, flags=re.I)
        info = cfg.get("info") if isinstance(cfg.get("info"), dict) else {}
        d = {"app": app, "platform": plat, "direction": "outgoing", "remote_id": rid,
             "remote_name": info.get("hostname"), "remote_user": info.get("username"),
             "remote_platform": info.get("platform"), "source": "config", "time_basis": "local:unknown",
             "log_path": path or name, "user": user_of(path),
             "remembered_password": True if cfg.get("password") else None,
             "note": "peer file: this installation connected OUT to this ID at least once (no session time in the "
                     "file; use the file's timestamps)"}
        return {"artifacts": [rart("remote.session", None, f"{app} outgoing connection (peer config): {rid}"
                                   + (f" ({info.get('hostname')})" if info.get("hostname") else ""), d, app, name,
                                   "peer")], "entities": [], "stats": {"sessions": 1}}
    opts = cfg.get("options") if isinstance(cfg.get("options"), dict) else {}
    facts = {k: (str(v)[:200]) for k, v in {**{k: v for k, v in cfg.items() if not isinstance(v, dict)},
                                              **opts}.items() if not SECRET_KEYS.search(k)}
    d = {"app": app, "platform": plat, "kind": "config", "config_file": path or name,
         "local_id": cfg.get("id") if isinstance(cfg.get("id"), str) else None,
         "local_id_encrypted": True if cfg.get("enc_id") and not cfg.get("id") else None,
         "permanent_password_set": True if cfg.get("password") else None,
         "rendezvous_server": opts.get("custom-rendezvous-server") or
         (cfg.get("rendezvous_server") if isinstance(cfg.get("rendezvous_server"), str) else None),
         "relay_server": opts.get("relay-server"), "settings": dict(list(facts.items())[:60]) or None,
         "source": "config", "user": user_of(path), "note": "passwords / keys / salts are not copied into the case"}
    if not any(d.get(k) for k in ("local_id", "local_id_encrypted", "permanent_password_set", "rendezvous_server",
                                  "settings")):
        return None
    title = f"{app} configuration ({name})" + (f": ID {d['local_id']}" if d["local_id"] else "") + \
        (", permanent (unattended) password SET" if d["permanent_password_set"] else "")
    return {"artifacts": [rart("remote.tool", None, title, d, app, name, "conf")], "entities": [], "stats": {}}


# ------------------------------------------------------------------ VNC configuration
def is_vnc_config(path: str, name: str) -> bool:
    low = name.lower()
    p = (path or "").replace("\\", "/").lower()
    return low == "ultravnc.ini" or (low in ("config", "default.vnc", "vncserver-x11", "vncserver") and
                                     ("/.vnc/" in p or "realvnc" in p)) or low.endswith(".vnc")


def parse_vnc_config(text: str, name: str, path: str) -> Optional[dict]:
    kv = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z][\w.]*)\s*[=:]\s*(.*)$", line)
        if m:
            kv[m.group(1)] = m.group(2).strip()
    if not kv:
        return None
    low = name.lower()
    app = "UltraVNC" if low == "ultravnc.ini" else "RealVNC"
    if low.endswith(".vnc"):     # viewer connection file
        host = kv.get("Host") or kv.get("host")
        if not host:
            return None
        d = {"app": app, "platform": platform_of(path, "windows"), "direction": "outgoing", "remote_name": host,
             "source": "config", "log_path": path or name, "user": user_of(path),
             "note": "saved VNC viewer connection (no session time in the file)"}
        return {"artifacts": [rart("remote.session", None, f"VNC viewer connection file: {host}", d, app, name, "vnc")],
                "entities": [], "stats": {"sessions": 1}}
    pw = any(re.fullmatch(r"(?i)passwd2?|password(viewonly)?|vncpassword", k) and v for k, v in kv.items())
    facts = {k: v[:200] for k, v in kv.items() if not SECRET_KEYS.search(k)}
    ft = next((v for k, v in kv.items() if re.search(r"(?i)filetransfer", k)), None)
    d = {"app": app, "platform": platform_of(path, "windows"), "kind": "config", "config_file": path or name,
         "password_set": True if pw else None, "file_transfer_setting": ft,
         "settings": dict(list(facts.items())[:60]) or None, "source": "config", "user": user_of(path),
         "note": "passwords are not copied into the case"}
    return {"artifacts": [rart("remote.tool", None, f"{app} configuration ({name})"
                               + (", password SET" if pw else ""), d, app, name, "conf")], "entities": [], "stats": {}}
