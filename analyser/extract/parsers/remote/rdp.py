"""Microsoft Remote Desktop (RDP) - direct and INDIRECT evidence.

* .rdp files (Default.rdp and saved connections): host, user, gateway and the redirection settings that matter for
  file movement (drivestoredirect, redirectdrives, redirectclipboard) -> remote.tool (kind rdp_file).
* bitmap cache (Cache????.bin / bcache*.bmc) -> remote.tool (kind bitmap_cache): outgoing sessions were made from
  this profile (tiles counted by windows/remote_access.py, not rendered).
* Terminal Server Client MRU / Servers (NTUSER.DAT) -> remote.session (outgoing, source 'config', no start time:
  only the key's last-write time is known and it is NOT presented as a session time).
* Event logs (via derived.py): Security 4624 type 10/12, 4778/4779, TerminalServices-RemoteConnectionManager 1149,
  LocalSessionManager 21/22/23/24/25, RDPClient (ClientActiveXCore) 1024/1102 -> remote.session with
  ``inferred=True`` and the inference rule.
* ``\\\\tsclient\\<drive>\\...`` file paths in LNK / Jump List / registry MRU / ShellBag data (via derived.py) ->
  remote.file_transfer ``inferred=True, method='drive_redirection'`` ONLY for a concrete file path.
"""
from __future__ import annotations

import re

from ._base import platform_of, rart, user_of

APP = "Remote Desktop"

PATH_PATTERNS = [
    {"platform": "windows", "glob": "**/*.rdp", "what": "RDP connection files (Default.rdp, saved connections)"},
    {"platform": "windows", "glob": "**/AppData/Local/Microsoft/Terminal Server Client/Cache/*",
     "what": "RDP bitmap cache"},
    {"platform": "windows", "glob": "**/Windows/System32/winevt/Logs/Security.evtx", "what": "logons 4624/4778/4779"},
    {"platform": "windows", "glob": "**/Windows/System32/winevt/Logs/*TerminalServices*.evtx",
     "what": "RDP 1149 / 21-25 / RDPClient 1024/1102"},
    {"platform": "windows", "glob": "**/Windows/System32/winevt/Logs/*RemoteDesktopServices*.evtx",
     "what": "RDP core events"},
    {"platform": "windows", "glob": "**/Windows/System32/winevt/Logs/Application.evtx",
     "what": "ScreenConnect / Chrome Remote Desktop events"},
    {"platform": "windows", "glob": "**/Windows/System32/winevt/Logs/System.evtx", "what": "service installs"},
    {"platform": "windows", "glob": "**/Windows/Prefetch/RDPCLIP.EXE-*.pf", "what": "rdpclip execution"},
    {"platform": "windows", "glob": "**/Windows/Prefetch/MSTSC.EXE-*.pf", "what": "RDP client execution"},
]

REDIRECT_KEYS = ("drivestoredirect", "redirectdrives", "redirectclipboard", "redirectprinters", "devicestoredirect",
                 "camerastoredirect", "redirectcomports", "redirectsmartcards", "remoteapplicationprogram",
                 "gatewayhostname", "authentication level", "prompt for credentials", "domain")


def rdp_file_tool(text: str, name: str, path: str) -> list:
    kv = {}
    for line in text.splitlines():
        m = re.match(r"^([^:]+):([sib]):(.*)$", line.strip())
        if m:
            kv[m.group(1).strip().lower()] = m.group(3).strip()
    host = kv.get("full address") or kv.get("alternate full address")
    if not (host or kv):
        return []
    drives = kv.get("drivestoredirect")
    settings = {k: kv[k] for k in REDIRECT_KEYS if k in kv}
    d = {"app": APP, "platform": "windows", "kind": "rdp_file", "config_file": path or name, "remote_host": host,
         "username": kv.get("username"), "settings": settings, "user": user_of(path),
         "drive_redirection": (drives if drives not in (None, "") else None),
         "clipboard_redirection": {"1": True, "0": False}.get(kv.get("redirectclipboard", "")),
         "source": "config",
         "note": "drive / clipboard redirection settings show what the connection was CONFIGURED to allow; they do not "
                 "prove that a file was transferred"}
    t = f"RDP connection file {name}: {host or '?'}" + (f" as {kv['username']}" if kv.get("username") else "")
    if drives:
        t += f", drives redirected: {drives}"
    return [rart("remote.tool", None, t, d, APP, name, "rdp")]


def bitmap_cache_tool(name: str, path: str, tiles) -> list:
    d = {"app": APP, "platform": "windows", "kind": "bitmap_cache", "install_evidence": path or name,
         "tiles": tiles, "user": user_of(path), "direction": "outgoing", "source": "cache",
         "note": "RDP bitmap cache: screen tiles of sessions made FROM this profile to another computer"}
    return [rart("remote.tool", None, f"RDP bitmap cache {name} (outgoing RDP used from this profile)", d, APP, name,
                 "cache")]


def mru_sessions(h, c) -> None:
    """NTUSER Terminal Server Client MRU / Servers -> remote.session (outgoing, no start time)."""
    base = "Software\\Microsoft\\Terminal Server Client"
    seen = set()
    k = h.root.get(base + "\\Default")
    for v in (k.values() if k else []):
        if re.fullmatch(r"(?i)mru\d+", v.name or "") and isinstance(v.value, str) and v.value:
            seen.add(v.value.lower())
            c.add("remote.session", None, f"RDP outgoing connection (client MRU): {v.value}",
                  {"app": APP, "platform": "windows", "direction": "outgoing", "remote_name": v.value,
                   "remote_ip": v.value if re.fullmatch(r"[\d.]+(:\d+)?", v.value) else None, "mru": v.name,
                   "source": "config", "time_basis": "utc",
                   "note": "mstsc 'Computer' history; no session time is recorded (MRU0 = most recent)",
                   "key_last_written": _iso(k.last_written)}, base + "\\Default", v.name)
    s = h.root.get(base + "\\Servers")
    for sk in (s.subkeys() if s else []):
        hint = sk.val("UsernameHint")
        c.add("remote.session", None, f"RDP outgoing connection (client server list): {sk.name}"
              + (f" as {hint}" if isinstance(hint, str) and hint else ""),
              {"app": APP, "platform": "windows", "direction": "outgoing", "remote_name": sk.name,
               "user_on_remote": hint if isinstance(hint, str) else None, "source": "config", "time_basis": "utc",
               "note": "a credential prompt for this server was completed at least once; key last written is the "
                       "most recent change of this entry, not a session time",
               "key_last_written": _iso(sk.last_written)}, base + "\\Servers\\" + sk.name)


def _iso(ts):
    from ._base import TS_MIN, TS_MAX
    import datetime as _dt
    if ts is None or not (TS_MIN <= ts <= TS_MAX):
        return None
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def platform_ok(path: str) -> bool:
    return platform_of(path, "windows") == "windows"
