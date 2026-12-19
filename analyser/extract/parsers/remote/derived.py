"""remote.* artifacts DERIVED from what other parsers already extracted (no second read of the evidence):

* event logs (win.event from windows/evtx.py): RDP sessions (4624 type 10/12, 4778/4779, 1149, LSM 21-25,
  RDPClient 1024/1102), ScreenConnect Application events (connect / disconnect / 'Transferred files with action'),
  Chrome Remote Desktop host events (source 'chromoting': 1 connected, 2 disconnected, 3 access denied,
  4 channel IP, 5 host started - per the Chromium remoting source).
* ``\\\\tsclient\\`` file paths in any artifact (LNK, Jump Lists, registry MRUs, ShellBags, Timeline ...) ->
  remote.file_transfer inferred (drive redirection), only when the path names a file.
* program execution / installation (Prefetch, BAM, UserAssist, Amcache, ShimCache, Uninstall) of a known remote tool
  -> remote.tool (incl. rdpclip.exe = RDP clipboard redirection process).
* Linux syslog/journal lines of the Chrome Remote Desktop host ('Client connected: ...').
"""
from __future__ import annotations

import re
from typing import Optional

from ._base import base_name, looks_like_file, rart, session_key, user_of

RDP = "Remote Desktop"

# executable (lower-case file name) -> app
EXES = {
    "anydesk.exe": "AnyDesk", "teamviewer.exe": "TeamViewer", "teamviewer_service.exe": "TeamViewer",
    "tv_w32.exe": "TeamViewer", "tv_x64.exe": "TeamViewer", "teamviewerqs.exe": "TeamViewer",
    "teamviewer_desktop.exe": "TeamViewer", "ultraviewer_desktop.exe": "UltraViewer",
    "ultraviewer_service.exe": "UltraViewer", "uv_x64.exe": "UltraViewer", "ultraviewer.exe": "UltraViewer",
    "rustdesk.exe": "RustDesk", "hoptodesk.exe": "HopToDesk", "srserver.exe": "Splashtop", "srmanager.exe": "Splashtop",
    "srservice.exe": "Splashtop", "strwinclt.exe": "Splashtop", "srfeature.exe": "Splashtop",
    "screenconnect.clientservice.exe": "ScreenConnect", "screenconnect.windowsclient.exe": "ScreenConnect",
    "connectwisecontrol.clientservice.exe": "ScreenConnect", "anyviewer.exe": "AnyViewer",
    "rcservice.exe": "AnyViewer", "aa_v3.exe": "Ammyy Admin", "ammyy_admin.exe": "Ammyy Admin",
    "aeroadmin.exe": "AeroAdmin", "supremo.exe": "Supremo", "supremoservice.exe": "Supremo",
    "supremohelper.exe": "Supremo", "rserver3.exe": "Radmin", "radmin.exe": "Radmin", "winvnc.exe": "UltraVNC",
    "tvnserver.exe": "TightVNC", "tvnviewer.exe": "TightVNC", "vncserver.exe": "RealVNC", "vncviewer.exe": "RealVNC",
    "vncserverui.exe": "RealVNC", "remoting_host.exe": "Chrome Remote Desktop",
    "remoting_desktop.exe": "Chrome Remote Desktop", "za_connect.exe": "Zoho Assist", "zohoassist.exe": "Zoho Assist",
    "zaservice.exe": "Zoho Assist", "logmein.exe": "LogMeIn", "lmiguardiansvc.exe": "LogMeIn",
    "logmeinsystray.exe": "LogMeIn", "lmi_rescue.exe": "LogMeIn", "quickassist.exe": "Quick Assist",
    "airdroid.exe": "AirDroid", "airdroid_cast.exe": "AirDroid", "mstsc.exe": RDP, "rdpclip.exe": RDP,
}
NAMES = re.compile(r"\b(anydesk|teamviewer|ultraviewer|rustdesk|hoptodesk|splashtop|screenconnect|connectwise control|"
                   r"anyviewer|ammyy|aeroadmin|supremo|radmin|realvnc|vnc server|vnc viewer|tightvnc|ultravnc|tigervnc|"
                   r"chrome remote desktop|zoho assist|logmein|quick assist|airdroid)\b", re.I)
NAME_APP = {"anydesk": "AnyDesk", "teamviewer": "TeamViewer", "ultraviewer": "UltraViewer", "rustdesk": "RustDesk",
            "hoptodesk": "HopToDesk", "splashtop": "Splashtop", "screenconnect": "ScreenConnect",
            "connectwise control": "ScreenConnect", "anyviewer": "AnyViewer", "ammyy": "Ammyy Admin",
            "aeroadmin": "AeroAdmin", "supremo": "Supremo", "radmin": "Radmin", "realvnc": "RealVNC",
            "vnc server": "RealVNC", "vnc viewer": "RealVNC", "tightvnc": "TightVNC", "ultravnc": "UltraVNC",
            "tigervnc": "TigerVNC", "chrome remote desktop": "Chrome Remote Desktop", "zoho assist": "Zoho Assist",
            "logmein": "LogMeIn", "quick assist": "Quick Assist", "airdroid": "AirDroid"}
EXEC_TYPES = {"win.prefetch": "Prefetch", "win.bam": "BAM", "win.userassist": "UserAssist", "win.amcache": "Amcache",
              "win.shimcache": "ShimCache"}
TSCLIENT = re.compile(r"(?:\\\\|//)tsclient[\\/][^\x00\r\n\"<>|*?]+", re.I)


def _iso(ts) -> Optional[str]:
    from ..windows._common import iso
    return iso(ts)


def augment(r: Optional[dict], name: str, path: str) -> None:
    """Append derived remote.* artifacts to a Windows / OS parser result (in place). Never raises."""
    if not r or not r.get("artifacts"):
        return
    try:
        arts = r["artifacts"]
        extra: list = []
        extra += _evtx(arts, name)
        extra += _tsclient(arts, name)
        extra += _execution(arts, name)
        extra += _crd_syslog(arts, name)
        extra += _legacy(arts, name, path)
        if extra:
            limit = 200_000
            arts.extend(extra[:max(0, limit - len(arts))])
            m = r.setdefault("meta", {})
            m["remote_access_derived"] = len(extra)
    except Exception as e:  # noqa: BLE001 - derived evidence must never lose the item
        r.setdefault("meta", {})["remote_access_derived_error"] = f"{type(e).__name__}: {str(e)[:200]}"


# ------------------------------------------------------------------ event logs
INFER_RDP = {
    "4624": "Security 4624 logon type 10/12 (RemoteInteractive) = an RDP / Terminal Services logon to this computer",
    "1149": "RemoteConnectionManager 1149 = network-level authentication of an RDP client succeeded (not proof of a "
            "completed logon)",
    "lsm": "LocalSessionManager 21/25 (logon / reconnect) .. 23/24 (logoff / disconnect) of the same session ID",
    "4778": "Security 4778/4779 = a window-station session was reconnected / disconnected (RDP or fast user switch)",
    "client": "RDPClient (ClientActiveXCore) 1024/1102 = mstsc on THIS computer connected OUT to the server named",
}


def _evtx(arts: list, name: str) -> list:
    out: list = []
    open_lsm: dict = {}
    open_4778: dict = {}
    open_sc: dict = {}
    for a in arts:
        if a.get("type") != "win.event":
            continue
        d = a.get("data") or {}
        eid, prov, cat = d.get("event_id"), (d.get("provider") or "").lower(), d.get("category")
        ts = a.get("ts")
        rid = d.get("record_id")
        base = {"platform": "windows", "source": "event", "time_basis": "utc", "start_ts": _iso(ts),
                "evidence_event_ids": [eid], "event_record_id": rid, "event_channel": d.get("channel"),
                "computer": d.get("computer"), "log_path": name}
        if eid == 4624 and cat == "logon" and d.get("logon_type") in (10, 12):
            s = dict(base, app=RDP, direction="incoming", user=d.get("user"), remote_ip=d.get("ip"),
                     remote_name=d.get("workstation"), session_type="control", auth=d.get("auth_package"),
                     logon_id=d.get("logon_id"), inferred=True, inference_rule=INFER_RDP["4624"])
            out.append(_sess(s, ts, name, rid, f"RDP incoming logon: {d.get('user') or '?'}"
                             + (f" from {d['ip']}" if d.get("ip") else "")))
        elif eid == 1149 and "remoteconnectionmanager" in prov:
            u = d.get("user")
            s = dict(base, app=RDP, direction="incoming", user=(f"{d['domain']}\\{u}" if d.get("domain") and u else u),
                     remote_ip=d.get("ip"), auth="network_level_authentication", inferred=True,
                     inference_rule=INFER_RDP["1149"])
            out.append(_sess(s, ts, name, rid, f"RDP incoming connection authenticated: {u or '?'}"
                             + (f" from {d['ip']}" if d.get("ip") else "")))
        elif "localsessionmanager" in prov and eid in (21, 22, 23, 24, 25):
            key = (d.get("session_id"), (d.get("user") or "").lower())
            if eid in (21, 25):
                s = dict(base, app=RDP, direction="incoming", user=d.get("user"), remote_ip=d.get("ip"),
                         vendor_session_id=d.get("session_id"), inferred=True, inference_rule=INFER_RDP["lsm"],
                         start_event="logon" if eid == 21 else "reconnect")
                if (d.get("address") or "").upper() == "LOCAL":
                    continue    # console logon, not remote
                out.append(None)  # placeholder keeps order; replaced on close (or at the end)
                open_lsm[key] = (s, ts, len(out) - 1)
            elif eid in (23, 24) and key in open_lsm:
                s, st, idx = open_lsm.pop(key)
                s["end_ts"] = _iso(ts)
                s["evidence_event_ids"] = s["evidence_event_ids"] + [eid]
                if ts is not None and st is not None and 0 <= ts - st < 30 * 86400:
                    s["duration_s"] = int(ts - st)
                out[idx] = _sess(s, st, name, s.get("event_record_id"),
                                 f"RDP session {s.get('vendor_session_id') or ''}: {s.get('user') or '?'}"
                                 + (f" from {s['remote_ip']}" if s.get("remote_ip") else ""))
        elif eid in (4778, 4779) and cat == "rdp" and "security" in prov:
            key = d.get("logon_id") or d.get("user")
            if eid == 4778:
                s = dict(base, app=RDP, direction="incoming", user=d.get("user"), remote_ip=d.get("ip"),
                         remote_name=d.get("client_name"), logon_id=d.get("logon_id"), inferred=True,
                         inference_rule=INFER_RDP["4778"], start_event="reconnect")
                out.append(None)
                open_4778[key] = (s, ts, len(out) - 1)
            elif key in open_4778:
                s, st, idx = open_4778.pop(key)
                s["end_ts"] = _iso(ts)
                s["evidence_event_ids"] = [4778, 4779]
                if ts is not None and st is not None and 0 <= ts - st < 30 * 86400:
                    s["duration_s"] = int(ts - st)
                out[idx] = _sess(s, st, name, s.get("event_record_id"), f"RDP session reconnected: "
                                 f"{s.get('user') or '?'}" + (f" from {s['remote_ip']}" if s.get("remote_ip") else ""))
        elif eid in (1024, 1102) and cat == "rdp_outgoing":
            s = dict(base, app=RDP, direction="outgoing", remote_name=d.get("server"), remote_ip=d.get("ip"),
                     inferred=True, inference_rule=INFER_RDP["client"])
            out.append(_sess(s, ts, name, rid, f"RDP outgoing connection to {d.get('server') or '?'}"))
        elif cat == "screenconnect":
            _screenconnect(d, ts, base, name, rid, open_sc, out)
        elif cat == "chromoting":
            out += _chromoting(d, ts, base, name, rid)
    # sessions whose end was never logged (still pending)
    for store in (open_lsm, open_4778, open_sc):
        for s, st, idx in store.values():
            out[idx] = _sess(s, st, name, s.get("event_record_id"), f"{s['app']} session (no end event): "
                             f"{s.get('user') or s.get('remote_name') or s.get('remote_ip') or '?'}")
    return [x for x in out if x]


def _sess(s: dict, ts, name: str, rid, title: str) -> dict:
    s = dict(s)
    s.setdefault("session_key", f"{s['app']}|{s.get('remote_id') or s.get('remote_ip') or s.get('user') or '?'}|"
                                f"{s.get('start_ts') or '?'}")
    return rart("remote.session", ts, title, s, s["app"], f"evtx:{name}", rid if rid is not None else "?")


SC = "ScreenConnect"
_SC_XFER = re.compile(r"Transferred files with action '?([^':]+)'?:\s*(.*)", re.I | re.S)


def _screenconnect(d: dict, ts, base: dict, name: str, rid, open_sc: dict, out: list) -> None:
    msg = d.get("message") or ""
    m = _SC_XFER.search(msg)
    if m:
        action = m.group(1).strip()
        files = [x.strip() for x in re.split(r"[\r\n]+", m.group(2)) if x.strip() and not
                 re.match(r"^(Version|Executed|Session|Host|Guest|Participant)\b", x.strip(), re.I)]
        sk = None
        if open_sc:
            s, st, _ = list(open_sc.values())[-1]
            sk = s.get("session_key") or f"{SC}|{s.get('remote_name') or '?'}|{s.get('start_ts') or '?'}"
            s["session_key"] = sk
        for i, f in enumerate(files[:500]):
            x = {"app": SC, "platform": "windows", "direction": "unknown", "file_name": base_name(f),
                 "path": f if re.search(r"[\\/]", f) else None, "ts": _iso(ts), "time_basis": "utc",
                 "status": "unknown", "method": "file_manager", "source": "event", "action_recorded": action,
                 "event_record_id": rid, "evidence_event_ids": [d.get("event_id")], "log_path": name,
                 "session_key": sk, "inferred": False, "raw_line": msg[:1000],
                 "note": "ScreenConnect Application event 'Transferred files with action'; the event does not state "
                         "the direction in a documented way - verify on the technician side / session database"}
            out.append(rart("remote.file_transfer", ts, f"ScreenConnect file transfer ({action}): {base_name(f)}", x,
                            SC, f"evtx:{name}", f"{rid}:{i}"))
        return
    low = msg.lower()
    if re.search(r"\bdisconnected\b", low):
        if open_sc:
            k = list(open_sc)[-1]
            s, st, idx = open_sc.pop(k)
            s["end_ts"] = _iso(ts)
            s["evidence_event_ids"] = s["evidence_event_ids"] + [d.get("event_id")]
            if ts is not None and st is not None and 0 <= ts - st < 30 * 86400:
                s["duration_s"] = int(ts - st)
            out[idx] = _sess(s, st, name, s.get("event_record_id"),
                             f"ScreenConnect session: {s.get('remote_name') or '?'}")
        return
    if re.search(r"\bconnected\b", low):
        who = re.match(r"^\s*(.*?)\s+connected\b", msg, re.I | re.S)
        s = dict(base, app=SC, direction="incoming", remote_name=(who.group(1).strip()[:200] if who else None),
                 raw_line=msg[:1000], session_type="control",
                 note="ScreenConnect client (guest) Application event; the named participant connected to this host")
        out.append(None)
        open_sc[(rid, len(out))] = (s, ts, len(out) - 1)


def _chromoting(d: dict, ts, base: dict, name: str, rid) -> list:
    eid = d.get("event_id")
    who = d.get("client")
    CRD = "Chrome Remote Desktop"
    if eid == 1:
        s = dict(base, app=CRD, direction="incoming", remote_id=who, session_type="control")
        return [_sess(s, ts, name, rid, f"Chrome Remote Desktop client connected: {who or '?'}")]
    if eid == 3:
        s = dict(base, app=CRD, direction="incoming", remote_id=who, auth="access_denied", status="denied")
        return [_sess(s, ts, name, rid, f"Chrome Remote Desktop access denied: {who or '?'}")]
    if eid == 4 and d.get("ip"):
        s = dict(base, app=CRD, direction="incoming", remote_id=who, remote_ip=d.get("ip"),
                 channel=d.get("channel"), connection=d.get("connection"),
                 note="channel route event (remote address of the connected client)")
        return [_sess(s, ts, name, rid, f"Chrome Remote Desktop client channel from {d.get('ip')}")]
    if eid == 5:
        return [rart("remote.tool", ts, f"Chrome Remote Desktop host started for {who or '?'}",
                     {"app": CRD, "platform": "windows", "kind": "host_started", "account": who, "source": "event",
                      "time_basis": "utc", "ts": _iso(ts)}, CRD, f"evtx:{name}", rid)]
    return []


# ------------------------------------------------------------------ \\tsclient\ paths
def _strings(v, depth=0):
    if depth > 3:
        return
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x, depth + 1)
    elif isinstance(v, (list, tuple)):
        for x in v[:400]:
            yield from _strings(x, depth + 1)


def _tsclient(arts: list, name: str) -> list:
    out, seen = [], set()
    for a in arts:
        t = a.get("type") or ""
        if t.startswith("remote."):
            continue
        d = a.get("data") or {}
        for s in _strings(d):
            if "tsclient" not in s.lower():
                continue
            for m in TSCLIENT.finditer(s):
                p = m.group(0).rstrip(" .,;").replace("/", "\\")
                if not looks_like_file(p) or (p.lower(), a.get("locator")) in seen:
                    continue
                seen.add((p.lower(), a.get("locator")))
                parts = re.split(r"\\+", p.lstrip("\\"))
                drv = parts[1] if len(parts) > 2 else None
                x = {"app": RDP, "platform": "windows", "direction": "unknown", "file_name": base_name(p),
                     "src_path": p, "client_drive": drv, "ts": _iso(a.get("ts")), "time_basis": "utc",
                     "status": "unknown", "method": "drive_redirection", "source": "derived",
                     "evidence_type": t, "evidence_locator": a.get("locator"), "evidence_title": a.get("title"),
                     "log_path": name, "inferred": True, "user": d.get("user"),
                     "inference_rule": f"{t} records the path {p}: a file on drive {drv or '?'} of the RDP CLIENT "
                                       "computer, reached from this computer through RDP drive redirection "
                                       "(\\\\tsclient). Shows the file was accessed across the session; a copy is "
                                       "not proven by this record alone",
                     "ts_note": "time of the source record (" + t + "), not necessarily the transfer time"}
                out.append(rart("remote.file_transfer", a.get("ts"), f"RDP drive redirection: {p}", x, RDP,
                                f"derived:{name}", len(out)))
    return out


# ------------------------------------------------------------------ execution / installation of remote tools
def _execution(arts: list, name: str) -> list:
    out, seen = [], set()
    for a in arts:
        t = a.get("type")
        d = a.get("data") or {}
        app = exe = None
        if t in EXEC_TYPES:
            exe = d.get("executable") or d.get("name") or base_name(d.get("path") or "")
            app = EXES.get((exe or "").lower())
            if t == "win.prefetch" and d.get("run_index"):
                continue
        elif t == "win.program.installed":
            m = NAMES.search(d.get("name") or "")
            app = NAME_APP.get(m.group(1).lower()) if m else None
        if not app:
            continue
        k = (app, t, (exe or d.get("name") or "").lower(), (d.get("path") or "").lower(), d.get("user_sid"))
        if k in seen:
            continue
        seen.add(k)
        if t == "win.program.installed":
            x = {"app": app, "platform": "windows", "kind": "installed", "product": d.get("name"),
                 "version": d.get("version"), "publisher": d.get("publisher"),
                 "install_path": d.get("install_location"), "install_date": d.get("install_date"),
                 "source": "registry", "evidence_type": t, "evidence_locator": a.get("locator")}
            title = f"{app} installed: {d.get('name')}"
        else:
            x = {"app": app, "platform": "windows", "kind": "execution", "executable": exe,
                 "executable_path": d.get("executable_path") or d.get("path"), "run_count": d.get("run_count"),
                 "last_run": _iso(a.get("ts")), "source": EXEC_TYPES[t].lower(), "evidence_type": t,
                 "evidence_locator": a.get("locator"), "user": d.get("user"), "user_sid": d.get("user_sid")}
            if exe and exe.lower() == "rdpclip.exe":
                x["kind"] = "clipboard_redirection_process"
                x["note"] = ("rdpclip.exe runs inside RDP sessions to share the clipboard (text and files) between "
                             "client and server; its execution shows clipboard redirection was active, not that a "
                             "particular file was copied")
            title = f"{app}: {exe} executed ({EXEC_TYPES[t]})"
        out.append(rart("remote.tool", a.get("ts"), title, x, app, f"derived:{name}", len(out)))
    return out


def _legacy(arts: list, name: str, path: str) -> list:
    """win.remote_access bitmap-cache artifacts (windows/remote_access.py) -> remote.tool."""
    from .rdp import bitmap_cache_tool
    out = []
    for a in arts:
        d = a.get("data") or {}
        if a.get("type") == "win.remote_access" and d.get("kind") == "bitmap_cache":
            out += bitmap_cache_tool(name, path, d.get("tiles"))
    return out


# ------------------------------------------------------------------ Linux syslog: Chrome Remote Desktop host
_CRD_LINE = re.compile(r"(Client connected|Client disconnected|Access denied for client|Channel IP for client):\s*"
                       r"(\S+)(?:\s+ip='([^']*)')?")


def _crd_syslog(arts: list, name: str) -> list:
    out = []
    for a in arts:
        if a.get("type") not in ("os.log", "os.event"):
            continue
        d = a.get("data") or {}
        msg = d.get("message") or d.get("msg") or a.get("title") or ""
        if "client" not in msg.lower():
            continue
        m = _CRD_LINE.search(msg)
        if not m or not re.search(r"remoting|chrome-remote-desktop|chromoting", str(d) + (a.get("title") or ""), re.I):
            continue
        kind, who, ip = m.groups()
        if kind == "Client disconnected":
            continue
        ipv = ip.rsplit(":", 1)[0] if ip and ip != "unknown" else None
        s = {"app": "Chrome Remote Desktop", "platform": "linux", "direction": "incoming", "remote_id": who,
             "remote_ip": ipv, "start_ts": _iso(a.get("ts")), "time_basis": "utc", "source": "log", "log_path": name,
             "raw_line": msg[:1000], "auth": "access_denied" if kind.startswith("Access") else None}
        s["session_key"] = session_key("Chrome Remote Desktop", who, None) if a.get("ts") is None else \
            f"Chrome Remote Desktop|{who}|{s['start_ts']}"
        out.append(rart("remote.session", a.get("ts"), f"Chrome Remote Desktop: {kind.lower()} {who}", s,
                        "Chrome Remote Desktop", f"derived:{name}", len(out)))
    return out


def user_from(path: str) -> Optional[str]:
    return user_of(path)
