"""Windows XML event logs (.evtx) via libevtx-python (LGPL-3, used as a library).

* Curated high-value events become ``win.event`` artifacts with plain-language titles (logons, account changes, RDP,
  USB, start/stop, time changes, log clearing, service installs, PowerShell, Defender, Wi-Fi).
* EVERY record (curated or not, including records recovered from slack) is written as one compact line to the item
  text so the whole log is keyword-searchable; per-log facets (event id / provider / level counts) go to meta.
* ``opts.evtx_all_events`` (default False) additionally stores every non-curated record as ``win.evtx.record``.
* ``iter_records`` serves the on-demand "All events" browser of the Windows feature.
"""
from __future__ import annotations

import collections
import html
import ipaddress
import re
from typing import Iterator, Optional

from ._common import Capped, art, filetime, iso

SRC = "evtx"
LEVELS = {0: "Information", 1: "Critical", 2: "Error", 3: "Warning", 4: "Information", 5: "Verbose"}
LOGON_TYPES = {0: "System", 2: "Interactive (keyboard)", 3: "Network", 4: "Batch", 5: "Service", 7: "Unlock",
               8: "Network (clear text)", 9: "New credentials (RunAs /netonly)", 10: "Remote interactive (RDP)",
               11: "Cached interactive", 12: "Cached remote interactive", 13: "Cached unlock"}
FAIL_STATUS = {"0xc000006a": "wrong password", "0xc0000064": "user name does not exist",
               "0xc0000234": "account locked out", "0xc0000072": "account disabled",
               "0xc000006f": "logon outside allowed hours", "0xc0000070": "workstation restriction",
               "0xc0000071": "password expired", "0xc0000193": "account expired",
               "0xc0000133": "clock out of sync with DC", "0xc0000224": "password must change",
               "0xc000015b": "logon type not granted", "0xc000006d": "bad user name or authentication data",
               "0xc000006e": "account restriction"}
NOISE_USERS = {"system", "local service", "network service", "anonymous logon", "-", ""}

_DATA_RE = re.compile(r'<Data Name="([^"]+)"\s*(?:/>|>(.*?)</Data>)', re.S)
_UDATA_RE = re.compile(r"<(\w+)>([^<]*)</\1>")
_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


def _fields(xml: str) -> dict:
    d = {}
    for k, v in _DATA_RE.findall(xml):
        d[k] = html.unescape((v or "").strip())
    i = xml.find("<UserData>")
    if i >= 0:
        ud = xml[i:xml.find("</UserData>", i)]
        for k, v in _UDATA_RE.findall(ud):
            d.setdefault(k, html.unescape(v.strip()))
        for k, v in _ATTR_RE.findall(ud):
            if k != "xmlns":
                d.setdefault(k, html.unescape(v))
    return d


def _v(d: dict, *keys) -> Optional[str]:
    for k in keys:
        v = d.get(k)
        if v not in (None, "", "-", "%%1793"):
            return v
    return None


def _user(d: dict, pre: str = "Target") -> Optional[str]:
    u, dom = _v(d, pre + "UserName"), _v(d, pre + "DomainName")
    return (f"{dom}\\{u}" if dom and u else u) or None


def _ip(v: Optional[str]) -> Optional[str]:
    if not v or v in ("-", "::1", "127.0.0.1", "0.0.0.0", "LOCAL"):
        return None
    v = v.strip()
    if v.startswith("::ffff:"):
        v = v[7:]
    try:
        ipaddress.ip_address(v)
        return v
    except ValueError:
        return None


def _lt(d: dict) -> tuple[Optional[int], str]:
    try:
        n = int(d.get("LogonType") or "")
    except ValueError:
        return None, ""
    return n, LOGON_TYPES.get(n, f"type {n}")


# ----------------------------------------------------------------- curated handlers: (title, category, extra) | None
def h_logon(eid, d, s):
    lt, ltn = _lt(d)
    u = _user(d)
    user = (_v(d, "TargetUserName") or "").lower()
    if lt in (0, 5) or user in NOISE_USERS or user.endswith("$") or user.startswith(("dwm-", "umfd-")):
        return None
    ip = _ip(_v(d, "IpAddress"))
    t = f"Logon: {u or '?'} — {ltn}" + (f" from {ip}" if ip else "") + \
        (f" (workstation {_v(d, 'WorkstationName')})" if _v(d, "WorkstationName") and not ip else "")
    return t, "logon", {"user": u, "logon_type": lt, "logon_type_name": ltn, "ip": ip,
                        "workstation": _v(d, "WorkstationName"), "logon_id": _v(d, "TargetLogonId"),
                        "process": _v(d, "ProcessName"), "auth_package": _v(d, "AuthenticationPackageName"),
                        "logon_process": _v(d, "LogonProcessName"), "elevated": _v(d, "ElevatedToken")}


def h_failed(eid, d, s):
    lt, ltn = _lt(d)
    u = _user(d)
    st = (_v(d, "SubStatus") or "").lower()
    if st in ("", "0x0"):
        st = (_v(d, "Status") or "").lower()
    reason = FAIL_STATUS.get(st, st or None)
    ip = _ip(_v(d, "IpAddress"))
    return (f"Failed logon: {u or '?'} — {reason or 'unknown reason'} ({ltn})" + (f" from {ip}" if ip else ""),
            "logon_failed", {"user": u, "logon_type": lt, "logon_type_name": ltn, "ip": ip, "status": st,
                             "reason": reason, "workstation": _v(d, "WorkstationName"),
                             "process": _v(d, "ProcessName")})


def h_logoff(eid, d, s):
    lt, ltn = _lt(d)
    user = (_v(d, "TargetUserName") or "").lower()
    if lt in (0, 5) or user in NOISE_USERS or user.endswith("$") or user.startswith(("dwm-", "umfd-")):
        return None
    u = _user(d)
    return (("User-initiated logoff" if eid == 4647 else "Logoff") + f": {u or '?'}" + (f" — {ltn}" if ltn else ""),
            "logoff", {"user": u, "logon_type": lt, "logon_type_name": ltn or None, "logon_id": _v(d, "TargetLogonId")})


def h_explicit(eid, d, s):
    ip = _ip(_v(d, "IpAddress"))
    return (f"Explicit credentials: {_user(d, 'Subject') or '?'} used {_user(d) or '?'} for "
            f"{_v(d, 'TargetServerName') or '?'}" + (f" ({ip})" if ip else ""),
            "logon_explicit", {"user": _user(d, "Subject"), "target_user": _user(d),
                               "target_server": _v(d, "TargetServerName"), "ip": ip, "process": _v(d, "ProcessName")})


ACCOUNT_TITLES = {4720: "User account created", 4722: "User account enabled", 4723: "Password change attempt",
                  4724: "Password reset attempt", 4725: "User account disabled", 4726: "User account deleted",
                  4738: "User account changed", 4740: "User account locked out", 4781: "Account renamed"}


def h_account(eid, d, s):
    t = ACCOUNT_TITLES[eid]
    tgt = _user(d)
    by = _user(d, "Subject")
    extra = {"target_user": tgt, "by": by, "target_sid": _v(d, "TargetSid")}
    if eid == 4781:
        extra["old_name"], extra["new_name"] = _v(d, "OldTargetUserName"), _v(d, "NewTargetUserName")
        tgt = f"{extra['old_name']} → {extra['new_name']}"
    return f"{t}: {tgt or '?'}" + (f" (by {by})" if by else ""), "account", extra


def h_group(eid, d, s):
    member = _v(d, "MemberName") or _v(d, "MemberSid")
    grp = _user(d)
    verb = "added to" if eid in (4728, 4732, 4756) else "removed from"
    by = _user(d, "Subject")
    return (f"Group membership: {member or '?'} {verb} {grp or '?'}" + (f" (by {by})" if by else ""), "account",
            {"member": member, "member_sid": _v(d, "MemberSid"), "group": grp, "by": by, "change": verb})


def h_timechange(eid, d, s):
    old, new = _v(d, "PreviousTime", "OldTime"), _v(d, "NewTime")
    proc = _v(d, "ProcessName")
    return (f"System time changed: {old or '?'} → {new or '?'}" + (f" by {proc}" if proc else ""), "time_change",
            {"previous_time": old, "new_time": new, "process": proc, "by": _user(d, "Subject"),
             "reason": _v(d, "Reason")})


def h_cleared(eid, d, s):
    ch = _v(d, "Channel") or ("Security" if eid == 1102 else None)
    by = _v(d, "SubjectUserName")
    dom = _v(d, "SubjectDomainName")
    return (f"Event log cleared: {ch or 'log'}" + (f" by {dom + chr(92) if dom else ''}{by}" if by else ""),
            "log_cleared", {"channel": ch, "by": by, "domain": dom})


def h_service(eid, d, s):
    name = _v(d, "ServiceName")
    img = _v(d, "ImagePath", "ServiceFileName")
    return (f"Service installed: {name or '?'}" + (f" → {img}" if img else ""), "service_install",
            {"service": name, "image_path": img, "service_type": _v(d, "ServiceType"),
             "start_type": _v(d, "StartType", "ServiceStartType"), "account": _v(d, "AccountName", "ServiceAccount")})


def h_simple(title, cat):
    def f(eid, d, s):
        return title, cat, {}
    return f


def h_unexpected(eid, d, s):
    when = " ".join(x for x in s[:2] if x) if s else ""
    return (f"Unexpected shutdown (previous shutdown at {when} was not clean)" if when else "Unexpected shutdown",
            "start_stop", {"previous_shutdown": when or None})


def h_1074(eid, d, s):
    p = (s + [""] * 7)[:7]
    proc, reason, typ, comment, user = p[0], p[2], p[4], p[5], p[6]
    return (f"{(typ or 'shutdown').capitalize()} initiated by {user or '?'} via {proc or '?'}"
            + (f" — {reason}" if reason else ""), "start_stop",
            {"process": proc, "reason": reason, "action": typ, "comment": comment, "user": user})


def h_kp41(eid, d, s):
    return ("System rebooted without a clean shutdown (crash, power loss or forced reset)", "start_stop",
            {"bugcheck_code": _v(d, "BugcheckCode"), "power_button": _v(d, "PowerButtonTimestamp")})


def h_rdp_auth(eid, d, s):
    u, dom, ip = _v(d, "Param1"), _v(d, "Param2"), _v(d, "Param3")
    return (f"RDP authentication succeeded: {dom + chr(92) if dom else ''}{u or '?'}" + (f" from {ip}" if ip else ""),
            "rdp", {"user": u, "domain": dom, "ip": _ip(ip), "address": ip})


RDP_LSM = {21: "RDP session logon", 22: "RDP shell start", 23: "RDP session logoff", 24: "RDP session disconnected",
           25: "RDP session reconnected"}


def h_rdp_lsm(eid, d, s):
    u, ip = _v(d, "User"), _v(d, "Address")
    return (f"{RDP_LSM[eid]}: {u or '?'}" + (f" from {ip}" if ip and ip != "LOCAL" else " (local console)"
                                               if ip == "LOCAL" else ""),
            "rdp", {"user": u, "session_id": _v(d, "SessionID"), "address": ip, "ip": _ip(ip)})


def h_partition(eid, d, s):
    man, mod, ser = _v(d, "Manufacturer"), _v(d, "Model"), _v(d, "SerialNumber")
    cap = _v(d, "Capacity")
    removed = cap in ("0", None) and not _v(d, "PartitionStyle")
    name = " ".join(x for x in (man, mod) if x) or "storage device"
    vols = [x for x in (vbr_serial(_v(d, f"Vbr{i}")) for i in range(4)) if x]
    return ((f"Storage device removed: {name}" if removed else f"Storage device connected: {name}")
            + (f" (serial {ser})" if ser else "") + (f", volume serial {vols[0]['volume_serial']}" if vols else ""),
            "usb",
            {"manufacturer": man, "model": mod, "serial": ser, "capacity": cap, "bus_type": _v(d, "BusType"),
             "device_id": _v(d, "DeviceId"), "parent_id": _v(d, "ParentId"), "disk_number": _v(d, "DiskNumber"),
             "removed": removed or None, "volumes": vols or None,
             "volume_serial": vols[0]["volume_serial"] if vols else None})


def vbr_serial(hexstr) -> Optional[dict]:
    """Partition/Diagnostic 1006 Vbr0..3 (hex of the volume boot record) -> file system + volume serial number."""
    if not hexstr:
        return None
    try:
        b = bytes.fromhex("".join(str(hexstr).split()))
    except ValueError:
        return None
    if len(b) < 0x70:
        return None
    import struct as _st
    if b[3:11] == b"NTFS    ":
        fs, sn = "NTFS", _st.unpack_from("<I", b, 0x48)[0]
    elif b[3:11] == b"EXFAT   ":
        fs, sn = "exFAT", _st.unpack_from("<I", b, 0x64)[0]
    elif b[0x52:0x57] == b"FAT32":
        fs, sn = "FAT32", _st.unpack_from("<I", b, 0x43)[0]
    elif b[0x36:0x39] == b"FAT":
        fs, sn = "FAT", _st.unpack_from("<I", b, 0x27)[0]
    else:
        return None
    return {"file_system": fs, "volume_serial": "%04X-%04X" % (sn >> 16, sn & 0xFFFF)}


def h_dfum(eid, d, s):
    inst = _v(d, "instance")
    act = {2003: "USB device connected (driver load start)", 2100: "USB device removal/power event",
           2102: "USB device removal/power event", 2101: "USB device power event", 2004: "USB device driver loaded",
           2010: "USB device driver loaded", 2105: "USB device removal"}.get(eid, f"Device event {eid}")
    ser = None
    m = re.search(r"USBSTOR#[^#]+#([^#&]+)", inst or "", re.I) or re.search(r"USB#VID_\w+&PID_\w+#([^#]+)", inst or "", re.I)
    if m:
        ser = m.group(1)
    return f"{act}: {inst or '?'}", "usb", {"instance": inst, "serial": ser, "lifetime": _v(d, "lifetime")}


def h_ps(eid, d, s):
    if eid == 4104:
        txt = _v(d, "ScriptBlockText") or ""
        one = " ".join(txt.split())[:160]
        return (f"PowerShell script block: {one}", "powershell",
                {"script": txt[:8000], "script_truncated": len(txt) > 8000 or None, "path": _v(d, "Path"),
                 "script_block_id": _v(d, "ScriptBlockId"), "part": f"{_v(d, 'MessageNumber')}/{_v(d, 'MessageTotal')}"})
    payload = _v(d, "Payload") or ""
    ctx = _v(d, "ContextInfo") or ""
    m = re.search(r"Command Name = ([^\r\n]+)", ctx)
    cmd = m.group(1).strip() if m else None
    return (f"PowerShell pipeline: {cmd or ' '.join(payload.split())[:120]}", "powershell",
            {"command": cmd, "payload": payload[:4000], "context": ctx[:2000]})


def h_defender(eid, d, s):
    name, path = _v(d, "Threat Name"), _v(d, "Path")
    act = {1116: "Malware detected", 1006: "Malware detected (scan)", 1015: "Suspicious behaviour detected"}.get(
        eid, "Malware action taken")
    if eid == 1117 and _v(d, "Action Name"):
        act += f" ({_v(d, 'Action Name')})"
    return (f"Defender: {act}: {name or '?'}" + (f" in {path}" if path else ""), "defender",
            {"threat": name, "severity": _v(d, "Severity Name"), "category": _v(d, "Category Name"),
             "path": path, "user": _v(d, "Detection User"), "process": _v(d, "Process Name"),
             "action": _v(d, "Action Name")})


def h_wlan(eid, d, s):
    ssid = _v(d, "SSID", "ProfileName")
    t = "Wi-Fi connected" if eid == 8001 else "Wi-Fi disconnected"
    return (f"{t}: {ssid or '?'}", "wifi", {"ssid": ssid, "interface": _v(d, "InterfaceDescription"),
                                            "bssid": _v(d, "BSSID"), "auth": _v(d, "AuthenticationAlgorithm"),
                                            "reason": _v(d, "Reason")})


def h_kgen(eid, d, s):
    if eid == 12:
        return "Operating system started", "start_stop", {"start_time": _v(d, "StartTime")}
    if eid == 13:
        return "Operating system shutting down", "start_stop", {"stop_time": _v(d, "StopTime")}
    return h_timechange(eid, d, s)


# --- os-artifacts: scheduled tasks, WMI persistence, Defender state, RDP client, session reconnects, processes
TASK_TITLES = {4698: "Scheduled task created", 4699: "Scheduled task deleted", 4700: "Scheduled task enabled",
               4701: "Scheduled task disabled", 4702: "Scheduled task updated",
               106: "Scheduled task registered", 140: "Scheduled task updated", 141: "Scheduled task deleted",
               129: "Scheduled task launched process", 200: "Scheduled task action started",
               201: "Scheduled task action completed"}


def h_task(eid, d, s):
    name = _v(d, "TaskName")
    by = _user(d, "Subject") or _v(d, "UserContext", "UserName")
    cmd = None
    xml = _v(d, "TaskContent", "TaskContentNew") or ""
    m = re.search(r"<Command>(.*?)</Command>(?:\s*<Arguments>(.*?)</Arguments>)?", html.unescape(xml), re.S)
    if m:
        cmd = " ".join(x for x in (m.group(1), m.group(2)) if x).strip()
    return (f"{TASK_TITLES[eid]}: {name or '?'}" + (f" → {cmd}" if cmd else "") + (f" (by {by})" if by else ""),
            "task", {"task": name, "by": by, "command": cmd or _v(d, "ActionName", "Path"),
                     "result_code": _v(d, "ResultCode"), "instance_id": _v(d, "TaskInstanceId"),
                     "process_id": _v(d, "ProcessID"), "task_xml": xml[:8000] or None})


def h_wmi(eid, d, s):
    if eid == 5861:
        cons = _v(d, "CONSUMER")
        return (f"WMI permanent event consumer registered: {cons or '?'}", "wmi",
                {"namespace": _v(d, "Namespace"), "ess": _v(d, "ESS"), "consumer": cons,
                 "possible_cause": (_v(d, "PossibleCause") or "")[:4000] or None})
    return (f"WMI temporary event subscription: {(_v(d, 'Query') or '?')[:160]}", "wmi",
            {"namespace": _v(d, "NamespaceName"), "query": _v(d, "Query"), "user": _v(d, "User"),
             "process_id": _v(d, "processid", "ClientProcessId")})


DEFENDER_STATE = {5001: "Real-time protection disabled", 5004: "Real-time protection configuration changed",
                  5007: "Configuration changed", 5010: "Spyware scanning disabled", 5012: "Virus scanning disabled",
                  5013: "Tamper protection blocked a change", 1013: "Malware history deleted",
                  1118: "Remediation failed", 1119: "Remediation critical failure"}


def h_defender_state(eid, d, s):
    old, new = _v(d, "Old Value"), _v(d, "New Value")
    t = f"Defender: {DEFENDER_STATE[eid]}"
    if new:
        t += f": {new[:200]}"
    return t, "defender", {"old_value": old, "new_value": new, "user": _v(d, "User", "Detection User"),
                           "threat": _v(d, "Threat Name"), "path": _v(d, "Path")}


def h_rdp_client(eid, d, s):
    v = _v(d, "Value", "ServerName") or (s[0] if s else None)
    t = "RDP client connecting to" if eid == 1024 else "RDP client multi-transport connection to"
    return f"{t} {v or '?'} (outgoing)", "rdp_outgoing", {"server": v, "ip": _ip(v)}


def h_session(eid, d, s):
    u = "\\".join(x for x in (_v(d, "AccountDomain"), _v(d, "AccountName")) if x) or None
    ip = _ip(_v(d, "ClientAddress"))
    t = "Session reconnected" if eid == 4778 else "Session disconnected"
    return (f"{t}: {u or '?'}" + (f" from {_v(d, 'ClientName') or ''} {ip or ''}".rstrip() if ip or _v(d, "ClientName")
                                 else ""), "rdp",
            {"user": u, "client_name": _v(d, "ClientName"), "ip": ip, "session": _v(d, "SessionName"),
             "logon_id": _v(d, "LogonID")})


def h_process(eid, d, s):
    img = _v(d, "NewProcessName")
    cmd = _v(d, "CommandLine")
    short = re.split(r"[\\/]", img or "?")[-1]
    return (f"Process created: {short}" + (f" — {cmd[:160]}" if cmd else ""), "process",
            {"image": img, "command_line": cmd, "user": _user(d, "Subject"), "parent": _v(d, "ParentProcessName"),
             "pid": _v(d, "NewProcessId"), "parent_pid": _v(d, "ProcessId"), "token_elevation": _v(d, "TokenElevationType")})


# --- remote-access (parsers/remote/derived.py turns these into remote.session / remote.file_transfer)
def h_screenconnect(eid, d, s):
    """ScreenConnect / ConnectWise Control client (guest) Application events: participant connected /
    disconnected, 'Transferred files with action ...' (Sigma: win_app_remote_access_tools_screenconnect_file_transfer)."""
    msg = "\n".join(x for x in s if x and x != "-") or "\n".join(v for v in d.values() if isinstance(v, str))
    if not msg.strip():
        return None
    first = msg.strip().splitlines()[0][:160]
    return f"ScreenConnect: {first}", "screenconnect", {"message": msg[:4000]}


CRD_EVENTS = {1: "client connected", 2: "client disconnected", 3: "access denied for client",
              4: "client channel IP", 5: "host started for user"}


def h_chromoting(eid, d, s):
    """Chrome Remote Desktop host (event source 'chromoting'; message ids per Chromium remoting/host/win)."""
    who = s[0] if s else None
    extra = {"client": who}
    if eid == 4 and len(s) >= 2:
        extra.update(ip=_ip((s[1] or "").rsplit(":", 1)[0].strip("[]")), address=s[1],
                     host_address=s[2] if len(s) > 2 else None, channel=s[3] if len(s) > 3 else None,
                     connection=s[4] if len(s) > 4 else None)
    return f"Chrome Remote Desktop: {CRD_EVENTS.get(eid, eid)}: {who or '?'}", "chromoting", extra


# (event id, provider substring (lower) or None) -> handler
CURATED = {
    (4624, "security-auditing"): h_logon, (4625, "security-auditing"): h_failed,
    (4634, "security-auditing"): h_logoff, (4647, "security-auditing"): h_logoff,
    (4648, "security-auditing"): h_explicit,
    **{(e, "security-auditing"): h_account for e in ACCOUNT_TITLES},
    **{(e, "security-auditing"): h_group for e in (4728, 4729, 4732, 4733, 4756, 4757)},
    (4616, "security-auditing"): h_timechange, (4697, "security-auditing"): h_service,
    (1102, "eventlog"): h_cleared, (104, "eventlog"): h_cleared,
    (7045, "service control manager"): h_service,
    (6005, "eventlog"): h_simple("Event log service started (system boot)", "start_stop"),
    (6006, "eventlog"): h_simple("Event log service stopped (clean shutdown)", "start_stop"),
    (6008, "eventlog"): h_unexpected, (1074, "user32"): h_1074, (41, "kernel-power"): h_kp41,
    (12, "kernel-general"): h_kgen, (13, "kernel-general"): h_kgen, (1, "kernel-general"): h_kgen,
    (1149, "remoteconnectionmanager"): h_rdp_auth,
    **{(e, "localsessionmanager"): h_rdp_lsm for e in RDP_LSM},
    (1006, "partition"): h_partition,
    **{(e, "driverframeworks-usermode"): h_dfum for e in (2003, 2004, 2010, 2100, 2101, 2102, 2105)},
    (4103, "powershell"): h_ps, (4104, "powershell"): h_ps,
    (1116, "defender"): h_defender, (1117, "defender"): h_defender,
    (8001, "wlan-autoconfig"): h_wlan, (8003, "wlan-autoconfig"): h_wlan,
    # --- os-artifacts
    **{(e, "security-auditing"): h_task for e in (4698, 4699, 4700, 4701, 4702)},
    **{(e, "taskscheduler"): h_task for e in (106, 140, 141, 129, 200, 201)},
    (5861, "wmi-activity"): h_wmi, (5860, "wmi-activity"): h_wmi,
    **{(e, "defender"): h_defender_state for e in DEFENDER_STATE},
    (1006, "defender"): h_defender, (1015, "defender"): h_defender,
    (1024, "terminalservices-clientactivexcore"): h_rdp_client, (1102, "terminalservices-clientactivexcore"): h_rdp_client,
    (4778, "security-auditing"): h_session, (4779, "security-auditing"): h_session,
    (4688, "security-auditing"): h_process,
    # --- remote-access
    **{(e, "screenconnect"): h_screenconnect for e in (0, 1, 2, 3, 4, 100, 101, 102, 103, 200, 201, 202, 203)},
    **{(e, "chromoting"): h_chromoting for e in CRD_EVENTS},
}
CURATED_IDS = {k[0] for k in CURATED}


def _handler(eid: int, provider: str):
    p = (provider or "").lower()
    for (e, sub), h in ((k, v) for k, v in CURATED.items() if k[0] == eid):
        if sub is None or sub in p:
            return h
    return None


def _open(opener):
    import pyevtx
    f = pyevtx.file()
    fo = opener()
    f.open_file_object(fo)
    return f, fo


def _records(f) -> Iterator[tuple[object, bool]]:
    for r in f.records:
        yield r, False
    try:
        for r in f.recovered_records:
            yield r, True
    except Exception:  # noqa: BLE001
        return


def _strings(r) -> list:
    out = []
    try:
        for i in range(min(r.number_of_strings or 0, 64)):
            try:
                out.append(r.get_string(i) or "")
            except Exception:  # noqa: BLE001
                out.append("")
    except Exception:  # noqa: BLE001
        pass
    return out


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return default


def iter_records(opener) -> Iterator[dict]:
    """Every record (live then recovered) as a compact dict: for the on-demand All-events browser."""
    f, fo = _open(opener)
    try:
        for r, rec in _records(f):
            eid = (_safe(lambda: r.event_identifier, 0) or 0) & 0xFFFF
            yield {"record_id": _safe(lambda: r.identifier), "event_id": eid,
                   "ts": filetime(_safe(lambda: r.get_written_time_as_integer(), 0)),
                   "provider": _safe(lambda: r.source_name) or "", "level": _safe(lambda: r.event_level),
                   "channel": _safe(lambda: r.channel_name) or "", "computer": _safe(lambda: r.computer_name) or "",
                   "strings": [x[:500] for x in _strings(r)[:24]], "recovered": rec,
                   "_rec": r}
    finally:
        _safe(f.close)
        _safe(fo.close)


def parse(opener, name: str, opts) -> dict:
    limit = int(getattr(opts, "max_artifacts", 200_000) or 200_000)
    all_events = bool(getattr(opts, "evtx_all_events", False))
    max_text = int(getattr(opts, "max_text_chars", 5_000_000) or 5_000_000)
    arts = Capped(limit)
    ents = []
    lines, ntext = [], 0
    ids, provs, levels, cats = collections.Counter(), collections.Counter(), collections.Counter(), collections.Counter()
    suppressed = 0
    channel = computer = None
    total = recovered = 0
    first = last = None
    f, fo = _open(opener)
    try:
        for r, rec in _records(f):
            total += 1
            recovered += rec
            eid = (_safe(lambda: r.event_identifier, 0) or 0) & 0xFFFF
            prov = _safe(lambda: r.source_name) or ""
            lvl = _safe(lambda: r.event_level)
            ts = filetime(_safe(lambda: r.get_written_time_as_integer(), 0))
            if ts is not None:
                first = ts if first is None else min(first, ts)
                last = ts if last is None else max(last, ts)
            channel = channel or _safe(lambda: r.channel_name)
            computer = computer or _safe(lambda: r.computer_name)
            ids[eid] += 1
            provs[prov] += 1
            levels[LEVELS.get(lvl, str(lvl))] += 1
            strs = _strings(r)
            rid = _safe(lambda: r.identifier)
            if ntext < max_text:
                ln = f"{iso(ts) or '-'} [{eid}] {prov}{' (recovered)' if rec else ''}: " + \
                    " | ".join(x.replace("\r", " ").replace("\n", " ")[:300] for x in strs if x and x != "-")
                lines.append(ln[:1200])
                ntext += len(lines[-1]) + 1
            h = _handler(eid, prov) if eid in CURATED_IDS else None
            if h is not None:
                xml = _safe(lambda: r.xml_string) or ""
                d = _fields(xml)
                res = _safe(lambda: h(eid, d, strs))
                if res is None:
                    suppressed += 1
                    continue
                title, cat, extra = res
                cats[cat] += 1
                data = {"event_id": eid, "provider": prov, "channel": channel, "computer": computer,
                        "record_id": rid, "level": LEVELS.get(lvl, lvl), "category": cat,
                        "recovered": rec or None, **{k: v for k, v in extra.items() if v not in (None, "")}}
                if extra.get("ip"):
                    ents.append(("ip", extra["ip"], extra["ip"]))
                arts.add(art("win.event", ts, title, data, f"evtx:{channel or name}:{rid}", SRC))
            elif all_events:
                arts.add(art("win.evtx.record", ts, f"[{eid}] {prov}: " + " | ".join(x for x in strs[:6] if x)[:200],
                             {"event_id": eid, "provider": prov, "channel": channel, "record_id": rid,
                              "level": LEVELS.get(lvl, lvl), "strings": [x[:300] for x in strs[:12]],
                              "recovered": rec or None}, f"evtx:{channel or name}:{rid}", SRC))
    finally:
        _safe(f.close)
        _safe(fo.close)
    meta = {"windows_artifact": "evtx", "evtx_channel": channel, "evtx_computer": computer, "evtx_records": total,
            "evtx_recovered_records": recovered or None, "evtx_first": iso(first), "evtx_last": iso(last),
            "evtx_event_ids": dict(ids.most_common(60)), "evtx_providers": dict(provs.most_common(30)),
            "evtx_levels": dict(levels), "evtx_curated": dict(cats),
            "evtx_suppressed_noise": suppressed or None,
            "support_note": "Event log parsed: curated events stored as artifacts; every record indexed as text"
                            + (" and stored as an artifact." if all_events else ".")}
    if suppressed:
        meta["evtx_suppressed_basis"] = ("logon/logoff records of SYSTEM, service and machine ($) accounts and logon "
                                         "types 0/5 are not stored as artifacts (still searchable in the text)")
    if arts.dropped:
        meta["artifacts_dropped"] = arts.dropped
    head = f"Windows event log {channel or name} on {computer or '?'}: {total} records"
    return {"artifacts": arts.items, "text": head + "\n" + "\n".join(lines), "meta": meta, "entities": ents,
            "doc_time": first}
