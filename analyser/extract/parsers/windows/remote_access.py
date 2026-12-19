"""Remote-access artifacts: AnyDesk, TeamViewer, Windows Remote Desktop (client side).

  * AnyDesk  ad.trace / ad_svc.trace (trace log)  -> session requests, 'Logged in from <ip>', authentication,
             remote OS/version, file transfer lines; connection_trace.txt -> incoming/outgoing sessions (remote ID,
             auth type). AnyDesk trace / connection_trace times are interpreted as UTC (public DFIR research reports
             UTC); every such artifact carries ``time_basis_assumed`` so the examiner verifies against a known event.
  * TeamViewer Connections_incoming.txt / Connections.txt (remote ID, name, start, end, local user, type) - times
             interpreted as UTC (assumed, flagged); TeamViewer*_Logfile.log -> participant / incoming / punch lines
             (LOCAL time, kept as ``time_local``).
  * RDP      Default.rdp / *.rdp (full address, username, gateway); bitmap cache files (Cache????.bin /
             bcache*.bmc: presence + tile count - tiles are not rendered); Terminal Server Client MRU and per-server
             UsernameHint in NTUSER.DAT (``add_from_ntuser``). Server-side RDP evidence (EVTX 1149 / 21 / 24 / 25 /
             4624 type 10) is curated by evtx.py.

remote-access module: the cross-platform parsers in analyser/extract/parsers/remote build on these functions (they
still produce the win.remote_access artifacts above) and add remote.session / remote.file_transfer / remote.tool
artifacts; ``add_from_ntuser`` / ``add_from_software`` also emit the remote.* registry facts.
"""
from __future__ import annotations

import datetime as _dt
import re
import struct
from typing import Optional

from ._common import Capped, art, iso

SRC = "remote_access"
ASSUMED = ("interpreted as UTC (vendor log; public DFIR research reports UTC) - verify against a known event before "
           "relying on it")

_AD = re.compile(r"^\s*(info|warning|error|debug|trace|fatal)\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?\s+"
                 r"(\S+)\s+(\d+)\s+(\d+)\s+(?:\d+\s+)?(\S+)\s+-\s+(.*)$", re.I)
_AD_KEYS = [
    (re.compile(r"Incoming session request:\s*(.*?)\s*\((\d+)\)", re.I), "incoming_request"),
    (re.compile(r"Logged in from ([0-9a-fA-F.:]+?):(\d+)", re.I), "logged_in_from"),
    (re.compile(r"Accept(?:ing|ed) from (\S+)", re.I), "accepted"),
    (re.compile(r"Authenticated with (.*)", re.I), "authenticated"),
    (re.compile(r"Remote OS:\s*(.*)", re.I), "remote_os"),
    (re.compile(r"Remote version:\s*(.*)", re.I), "remote_version"),
    (re.compile(r"Client-ID:\s*(\d+)", re.I), "client_id"),
    (re.compile(r"Preparing files in\s*(.*)", re.I), "file_transfer"),
    (re.compile(r"(?:Session stopped|Session closed)(.*)", re.I), "session_end"),
    (re.compile(r"Profile was used:\s*(.*)", re.I), "profile"),
    (re.compile(r"Connecting to\s*(.*)", re.I), "outgoing"),
]
_AD_CONN = re.compile(r"^(Incoming|Outgoing)\s+(\d{4}-\d\d-\d\d),?\s+(\d\d:\d\d(?::\d\d)?)\s+(\S+)\s+(\d+)(?:\s+(\d+))?",
                      re.I)
_TV_CONN = re.compile(r"^(\d{6,12})\t([^\t]*)\t(\d\d-\d\d-\d{4} \d\d:\d\d:\d\d)\t(\d\d-\d\d-\d{4} \d\d:\d\d:\d\d)?\t?"
                      r"([^\t]*)\t?([^\t]*)\t?([^\t]*)")
_TV_LOG = re.compile(r"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d)(?:\.\d+)?\s+(\d+)\s+(\d+)\s+(\S+)\s+(.*)$")
_TV_KEYS = re.compile(r"AddParticipant|incoming|punch received|Remote session|Connected to|CLogin|"
                      r"authenticat|partner|File transfer|session ended|ParticipantManager", re.I)


def _utc(s: str, fmt: str) -> Optional[float]:
    try:
        return _dt.datetime.strptime(s, fmt).replace(tzinfo=_dt.timezone.utc).timestamp()
    except ValueError:
        return None


# ------------------------------------------------------------------ AnyDesk
def is_anydesk_trace(name: str, head: bytes) -> bool:
    low = name.lower()
    return low in ("ad.trace", "ad_svc.trace") or (low.endswith(".trace") and b"anydesk" in head.lower())


def anydesk_trace(text: str, name: str, limit: int) -> dict:
    arts = Capped(limit)
    ips = []
    for i, line in enumerate(text.splitlines()):
        m = _AD.match(line)
        if not m:
            continue
        lvl, t, proc, pid, tid, comp, msg = m.groups()
        for rx, kind in _AD_KEYS:
            k = rx.search(msg)
            if not k:
                continue
            ts = _utc(t, "%Y-%m-%d %H:%M:%S")
            d = {"tool": "AnyDesk", "kind": kind, "message": msg[:2000], "component": comp, "process": proc,
                 "pid": pid, "line": i + 1, "log": name, "time_recorded": t, "ts_basis": "trace time " + ASSUMED,
                 "time_basis_assumed": True}
            if kind == "incoming_request":
                d.update(remote_name=k.group(1), remote_id=k.group(2))
            elif kind == "logged_in_from":
                d.update(ip=k.group(1), port=k.group(2))
                ips.append(k.group(1))
            elif kind == "client_id":
                d["client_id"] = k.group(1)
            elif kind in ("remote_os", "remote_version", "authenticated", "file_transfer", "profile", "accepted",
                          "outgoing"):
                d["value"] = k.group(1).strip()[:500]
            arts.add(art("win.remote_access", ts, f"AnyDesk: {msg[:200]}", d, f"anydesk:{name}:{i + 1}", SRC))
            break
    meta = {"windows_artifact": "anydesk_trace", "remote_access_events": len(arts.items)}
    return {"artifacts": arts.items, "text": text, "meta": meta,
            "entities": [("ip", ip, ip) for ip in dict.fromkeys(ips)]}


def anydesk_connections(text: str, name: str, limit: int) -> Optional[dict]:
    arts = Capped(limit)
    for i, line in enumerate(text.splitlines()):
        m = _AD_CONN.match(line.strip())
        if not m:
            continue
        direction, day, hm, auth, rid, lid = m.groups()
        t = f"{day} {hm}" + (":00" if len(hm) == 5 else "")
        ts = _utc(t, "%Y-%m-%d %H:%M:%S")
        arts.add(art("win.remote_access", ts, f"AnyDesk {direction.lower()} session: remote ID {rid} ({auth})",
                     {"tool": "AnyDesk", "kind": "connection", "direction": direction.lower(), "auth": auth,
                      "remote_id": rid, "local_id": lid, "time_recorded": t, "line": i + 1, "log": name,
                      "ts_basis": "connection_trace time " + ASSUMED, "time_basis_assumed": True},
                     f"anydesk:{name}:{i + 1}", SRC))
    if not arts.items:
        return None
    return {"artifacts": arts.items, "text": text, "meta": {"windows_artifact": "anydesk_connection_trace"}}


# ------------------------------------------------------------------ TeamViewer
def is_teamviewer_conn(name: str) -> bool:
    return name.lower() in ("connections_incoming.txt", "connections.txt")


def teamviewer_connections(text: str, name: str, limit: int) -> Optional[dict]:
    arts = Capped(limit)
    incoming = "incoming" in name.lower()
    for i, line in enumerate(text.splitlines()):
        m = _TV_CONN.match(line.rstrip("\r\n"))
        if not m:
            continue
        rid, rname, start, end, user, ctype, sid = m.groups()
        ts = _utc(start, "%d-%m-%Y %H:%M:%S")
        d = {"tool": "TeamViewer", "kind": "connection", "direction": "incoming" if incoming else "outgoing",
             "remote_id": rid, "remote_name": rname or None, "start_recorded": start, "end_recorded": end or None,
             "end": iso(_utc(end, "%d-%m-%Y %H:%M:%S")) if end else None, "local_user": user or None,
             "connection_type": ctype or None, "session_id": sid or None, "line": i + 1, "log": name,
             "ts_basis": "connection start " + ASSUMED, "time_basis_assumed": True}
        arts.add(art("win.remote_access", ts, f"TeamViewer {d['direction']} {ctype or 'session'}: {rid}"
                     + (f" ({rname})" if rname else "") + (f" as {user}" if user else ""), d,
                     f"teamviewer:{name}:{i + 1}", SRC))
    if not arts.items:
        return None
    return {"artifacts": arts.items, "text": text, "meta": {"windows_artifact": "teamviewer_connections"}}


def is_teamviewer_log(name: str) -> bool:
    low = name.lower()
    return low.startswith("teamviewer") and "logfile" in low and low.endswith(".log")


def teamviewer_log(text: str, name: str, limit: int) -> dict:
    arts = Capped(min(limit, 20000))
    ips = []
    for i, line in enumerate(text.splitlines()):
        m = _TV_LOG.match(line)
        if not m or not _TV_KEYS.search(m.group(5)):
            continue
        t, pid, tid, ctx, msg = m.groups()
        ip = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", msg)
        if ip:
            ips.append(ip.group(1))
        arts.add(art("win.remote_access", None, f"TeamViewer log: {msg[:200]}",
                     {"tool": "TeamViewer", "kind": "log", "message": msg[:2000], "time_local": t.replace("/", "-"),
                      "local_time_fields": ["time_local"], "ip": ip.group(1) if ip else None, "pid": pid,
                      "line": i + 1, "log": name}, f"teamviewer:{name}:{i + 1}", SRC))
    return {"artifacts": arts.items, "text": text,
            "meta": {"windows_artifact": "teamviewer_log", "remote_access_events": len(arts.items)},
            "entities": [("ip", x, x) for x in dict.fromkeys(ips)]}


# ------------------------------------------------------------------ RDP client
def is_rdp_file(name: str, text_head: str) -> bool:
    return name.lower().endswith(".rdp") and ("full address:s:" in text_head.lower() or
                                              "screen mode id:" in text_head.lower())


def rdp_file(text: str, name: str) -> dict:
    kv = {}
    for line in text.splitlines():
        m = re.match(r"^([^:]+):([sib]):(.*)$", line.strip())
        if m:
            kv[m.group(1).strip().lower()] = m.group(3).strip()
    host = kv.get("full address") or kv.get("alternate full address")
    d = {"tool": "Remote Desktop", "kind": "rdp_file", "host": host, "username": kv.get("username") or None,
         "gateway": kv.get("gatewayhostname") or None, "file": name,
         "settings": {k: v for k, v in kv.items() if k in ("domain", "remoteapplicationprogram", "drivestoredirect",
                                                           "redirectclipboard", "authentication level")} or None}
    return {"artifacts": [art("win.remote_access", None, f"RDP connection file: {host or '?'}"
                              + (f" as {d['username']}" if d["username"] else ""), d, f"rdp:{name}", SRC)],
            "text": text, "meta": {"windows_artifact": "rdp_file"}}


def is_bitmap_cache(name: str, head: bytes) -> bool:
    low = name.lower()
    return (head[:8] == b"RDP8bmp\x00") or (low.startswith("bcache") and low.endswith(".bmc")) or \
        (re.fullmatch(r"cache\d{4}\.bin", low) is not None and head[:7] == b"RDP8bmp")


def bitmap_cache(data: bytes, name: str) -> dict:
    tiles = 0
    if data[:8] == b"RDP8bmp\x00":
        p = 12
        while p + 12 <= len(data):
            w, h = struct.unpack_from("<HH", data, p + 8)
            if not (0 < w <= 256 and 0 < h <= 256):
                break
            p += 12 + w * h * 4
            if p > len(data):
                break
            tiles += 1
        fmt = "RDP8 cache (Cache????.bin)"
    else:
        fmt = "legacy bitmap cache (.bmc)"
        tiles = None
    d = {"tool": "Remote Desktop", "kind": "bitmap_cache", "file": name, "format": fmt, "size": len(data),
         "tiles": tiles, "note": "Tiles are screen fragments of remote sessions made FROM this profile; they are "
                                 "counted, not rendered."}
    return {"artifacts": [art("win.remote_access", None, f"RDP bitmap cache present: {name}"
                              + (f" ({tiles} tiles)" if tiles else ""), d, f"rdpcache:{name}", SRC)],
            "text": f"RDP bitmap cache {name}: {fmt}, {tiles if tiles is not None else '?'} tiles",
            "meta": {"windows_artifact": "rdp_bitmap_cache"}}


def add_from_ntuser(h, c) -> None:
    """Terminal Server Client: Default (MRU0..9 = hosts typed in mstsc) and Servers\\<host> (UsernameHint)."""
    base = "Software\\Microsoft\\Terminal Server Client"
    k = h.root.get(base + "\\Default")
    for v in (k.values() if k else []):
        if re.fullmatch(r"(?i)mru\d+", v.name or "") and isinstance(v.value, str) and v.value:
            first = v.name.upper() == "MRU0"
            c.add("win.remote_access", k.last_written if first else None, f"RDP client connected to (MRU): {v.value}",
                  {"tool": "Remote Desktop", "kind": "rdp_mru", "host": v.value, "mru": v.name,
                   "key_last_written": iso(k.last_written),
                   "ts_basis": "key last written (most recent entry MRU0)" if first else None},
                  base + "\\Default", v.name)
    s = h.root.get(base + "\\Servers")
    for sk in (s.subkeys() if s else []):
        hint = sk.val("UsernameHint")
        c.add("win.remote_access", sk.last_written, f"RDP client server entry: {sk.name}"
              + (f" as {hint}" if isinstance(hint, str) and hint else ""),
              {"tool": "Remote Desktop", "kind": "rdp_server", "host": sk.name,
               "username_hint": hint if isinstance(hint, str) else None,
               "cert_hash": sk.val("CertHash").hex() if isinstance(sk.val("CertHash"), bytes) else None,
               "key_last_written": iso(sk.last_written), "ts_basis": "key last written"},
              base + "\\Servers\\" + sk.name)
    try:   # remote-access: the same entries as remote.session (outgoing, no session time)
        from ..remote import rdp as _rdp
        _rdp.mru_sessions(h, c)
    except Exception as e:  # noqa: BLE001
        c.meta.setdefault("extra_errors", {})["remote_mru"] = f"{type(e).__name__}: {str(e)[:200]}"


def add_from_software(h, c) -> None:
    """SOFTWARE hive: TeamViewer ClientID / version (remote.tool). Installed remote tools (Uninstall) are derived
    from win.program.installed by parsers/remote/derived.py."""
    from ..remote import teamviewer as _tv
    _tv.add_registry(h, c)
