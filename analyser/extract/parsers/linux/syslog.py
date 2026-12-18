"""Text system logs (auth.log / secure / syslog / messages / kern.log / daemon.log) and the curated-event classifier
shared with the journal reader (journal.py).

Line formats:
  * RFC 3339 (rsyslog high-precision, Ubuntu 23.10+ default): '2024-03-05T10:00:00.123456+05:30 host ident[pid]: msg'
    -> converted to UTC (the offset is in the line).
  * RFC 3164 (classic): 'Mar  5 10:00:00 host ident[pid]: msg' - NO year and NO zone: kept as ``time_local`` (ts None);
    the examiner supplies year and zone (docs/validation/os-artifacts.md).
Curated events (``classify``): SSH logons / failures / invalid users, PAM sessions, su / sudo, systemd-logind
sessions, account and group changes, password changes, cron runs, USB device connections (kernel), boots.
Every line is indexed as item text.
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Optional

from . import art

R3339 = re.compile(r"^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:?\d\d)\s+(\S+)\s+"
                   r"([^\s:\[]+)(?:\[(\d+)\])?:\s?(.*)$")
R3164 = re.compile(r"^(\w{3})\s+(\d{1,2}) (\d\d:\d\d:\d\d) (\S+) ([^\s:\[]+)(?:\[(\d+)\])?:\s?(.*)$")
LOG_NAMES = re.compile(r"^(auth|syslog|messages|secure|kern|daemon|user)(\.log)?([.-]\d+|-\d{8})?$")

RULES = [
    ("os.logon", "ssh_accepted", re.compile(r"Accepted (\S+) for (\S+) from (\S+) port (\d+)"),
     lambda m: ({"method": m.group(1), "user": m.group(2), "ip": m.group(3), "port": m.group(4), "result": "success",
                 "service": "ssh"}, f"SSH logon: {m.group(2)} from {m.group(3)} ({m.group(1)})")),
    ("os.logon", "ssh_failed", re.compile(r"Failed (\S+) for (invalid user )?(\S+) from (\S+) port (\d+)"),
     lambda m: ({"method": m.group(1), "user": m.group(3), "ip": m.group(4), "port": m.group(5), "result": "failure",
                 "invalid_user": bool(m.group(2)) or None, "service": "ssh"},
                f"SSH failed logon: {m.group(3)} from {m.group(4)}" + (" (invalid user)" if m.group(2) else ""))),
    ("os.logon", "ssh_invalid_user", re.compile(r"^Invalid user (\S*) from (\S+)"),
     lambda m: ({"user": m.group(1), "ip": m.group(2), "result": "failure", "invalid_user": True, "service": "ssh"},
                f"SSH invalid user: {m.group(1)} from {m.group(2)}")),
    ("os.logon", "session_opened",
     re.compile(r"pam_unix\(([^:]+):session\): session opened for user (\S+?)(?:\(uid=\d+\))?(?: by (\S*?)(?:\(uid=\d+\))?)?$"),
     lambda m: ({"service": m.group(1), "user": m.group(2), "by": m.group(3) or None, "result": "session_opened"},
                f"Session opened ({m.group(1)}): {m.group(2)}" + (f" by {m.group(3)}" if m.group(3) else ""))),
    ("os.logon", "session_closed", re.compile(r"pam_unix\(([^:]+):session\): session closed for user (\S+)"),
     lambda m: ({"service": m.group(1), "user": m.group(2), "result": "session_closed"},
                f"Session closed ({m.group(1)}): {m.group(2)}")),
    ("os.logon", "auth_failure",
     re.compile(r"pam_unix\(([^:]+):auth\): authentication failure;.*?(?:ruser=(\S*))?.*?rhost=(\S*)\s*(?:user=(\S+))?"),
     lambda m: ({"service": m.group(1), "user": m.group(4), "ip": m.group(3) or None, "result": "failure"},
                f"Authentication failure ({m.group(1)})" + (f": {m.group(4)}" if m.group(4) else ""))),
    ("os.logon", "logind_new", re.compile(r"New session (\S+) of user (\S+?)\.?$"),
     lambda m: ({"session": m.group(1), "user": m.group(2), "result": "session_opened", "service": "systemd-logind"},
                f"New login session {m.group(1)}: {m.group(2)}")),
    ("os.event", "sudo", re.compile(r"^\s*(\S+) : (?:.*?; )?TTY=(\S+) ; PWD=(\S+) ; USER=(\S+) ; (?:.*?; )?COMMAND=(.*)$"),
     lambda m: ({"user": m.group(1), "tty": m.group(2), "cwd": m.group(3), "as_user": m.group(4),
                 "command": m.group(5)[:4000]}, f"sudo: {m.group(1)} ran as {m.group(4)}: {m.group(5)[:160]}")),
    ("os.event", "su", re.compile(r"(?:Successful su for|\(to (\S+)\)) (\S+)(?: by (\S+))?"),
     lambda m: ({"user": m.group(3) or m.group(2), "as_user": m.group(1) or m.group(2)},
                f"su: {m.group(3) or m.group(2)} → {m.group(1) or m.group(2)}")),
    ("os.event", "user_created", re.compile(r"new user: name=([^,]+), UID=(\d+)"),
     lambda m: ({"user": m.group(1), "uid": m.group(2), "kind": "account"}, f"User account created: {m.group(1)} "
                                                                             f"(UID {m.group(2)})")),
    ("os.event", "group_created", re.compile(r"new group: name=([^,]+), GID=(\d+)"),
     lambda m: ({"group": m.group(1), "gid": m.group(2), "kind": "account"}, f"Group created: {m.group(1)}")),
    ("os.event", "user_deleted", re.compile(r"delete user '([^']+)'"),
     lambda m: ({"user": m.group(1), "kind": "account"}, f"User account deleted: {m.group(1)}")),
    ("os.event", "group_member_added", re.compile(r"add '([^']+)' to (?:shadow )?group '([^']+)'"),
     lambda m: ({"user": m.group(1), "group": m.group(2), "kind": "account"},
                f"User {m.group(1)} added to group {m.group(2)}")),
    ("os.event", "password_changed", re.compile(r"password changed for (\S+)"),
     lambda m: ({"user": m.group(1), "kind": "account"}, f"Password changed: {m.group(1)}")),
    ("os.event", "cron_run", re.compile(r"^\((\S+)\) CMD \((.*)\)\s*$"),
     lambda m: ({"user": m.group(1), "command": m.group(2)[:4000]}, f"cron ran for {m.group(1)}: {m.group(2)[:160]}")),
    ("os.event", "usb_connected",
     re.compile(r"usb (\S+): New USB device found, idVendor=(\w{4}), idProduct=(\w{4})"),
     lambda m: ({"bus_id": m.group(1), "vid": m.group(2).upper(), "pid": m.group(3).upper(), "kind": "usb"},
                f"USB device connected: VID_{m.group(2).upper()} PID_{m.group(3).upper()} ({m.group(1)})")),
    ("os.event", "boot", re.compile(r"^Linux version (\S+)"),
     lambda m: ({"kernel": m.group(1), "kind": "boot"}, f"System boot (kernel {m.group(1)})")),
]
_USB_DETAIL = re.compile(r"usb (\S+): (Product|Manufacturer|SerialNumber): (.*)$")


def classify(ident: str, msg: str) -> Optional[tuple[str, str, dict, str]]:
    """(type, event, data, title) for a curated message, else None."""
    for typ, ev, rx, fn in RULES:
        if ev == "cron_run" and "cron" not in (ident or "").lower():
            continue
        if ev in ("usb_connected", "boot") and (ident or "").lower() not in ("kernel", ""):
            continue
        m = rx.search(msg)
        if m:
            d, title = fn(m)
            d = {k: v for k, v in d.items() if v not in (None, "")}
            d["event"] = ev
            return typ, ev, d, title
    return None


class Curator:
    """Feeds lines in order; attaches kernel 'Product / Manufacturer / SerialNumber' detail lines to the preceding
    'New USB device found' event of the same bus id."""

    def __init__(self, limit: int, name: str, src: str):
        self.items: list = []
        self.limit = limit
        self.name = name
        self.src = src
        self.usb: dict = {}
        self.dropped = 0
        self.ips: list = []

    def feed(self, ts, time_local, host, ident, pid, msg, loc, extra=None):
        if (ident or "").lower() == "kernel":
            m = _USB_DETAIL.search(msg)
            if m and m.group(1) in self.usb:
                a = self.usb[m.group(1)]
                key = {"Product": "product", "Manufacturer": "manufacturer", "SerialNumber": "serial"}[m.group(2)]
                a["data"][key] = m.group(3).strip()
                if key in ("product", "serial"):
                    a["title"] = (f"USB device connected: {a['data'].get('manufacturer', '')} "
                                  f"{a['data'].get('product', '')} serial {a['data'].get('serial', '?')}").replace("  ", " ")[:300]
                return
        c = classify(ident, msg)
        if not c:
            return
        typ, ev, d, title = c
        if len(self.items) >= self.limit:
            self.dropped += 1
            return
        d.update({"host": host, "ident": ident, "pid": pid, "message": msg[:2000], "log": self.name,
                  "time_local": time_local, "local_time_fields": ["time_local"] if time_local else None})
        if extra:
            d.update(extra)
        if d.get("ip"):
            self.ips.append(d["ip"])
        a = art(typ, ts, title, d, loc, self.src)
        self.items.append(a)
        if ev == "usb_connected":
            self.usb[d["bus_id"]] = a


def _ts3339(day: str, t: str, z: str) -> Optional[float]:
    try:
        base = _dt.datetime.strptime(f"{day} {t}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    if z == "Z":
        off = 0
    else:
        z = z.replace(":", "")
        off = (1 if z[0] == "+" else -1) * (int(z[1:3]) * 60 + int(z[3:5]))
    return (base - _dt.timedelta(minutes=off)).replace(tzinfo=_dt.timezone.utc).timestamp()


def is_syslog(name: str, head: bytes) -> bool:
    if not LOG_NAMES.match(name.lower()):
        return False
    first = head[:2048].decode("utf-8", "replace").splitlines()[:5]
    return any(R3339.match(x) or R3164.match(x) for x in first)


def parse(text: str, name: str, limit: int) -> dict:
    cur = Curator(limit, name, "syslog")
    n = n3339 = 0
    first = last = None
    for i, line in enumerate(text.splitlines()):
        m = R3339.match(line)
        if m:
            day, t, z, host, ident, pid, msg = m.groups()
            ts = _ts3339(day, t, z)
            tl = None
            n3339 += 1
            if ts is not None:
                first = ts if first is None else min(first, ts)
                last = ts if last is None else max(last, ts)
        else:
            m = R3164.match(line)
            if not m:
                continue
            mon, dd, t, host, ident, pid, msg = m.groups()
            ts, tl = None, f"{mon} {int(dd):2d} {t}"
        n += 1
        cur.feed(ts, tl, host, ident, pid, msg, f"syslog:{name}:{i + 1}", {"line": i + 1})
    meta = {"os_artifact": "syslog", "log_lines": n, "curated_events": len(cur.items),
            "time_format": "RFC 3339 (UTC converted)" if n3339 and n3339 == n else
            ("RFC 3164 (no year / zone: times kept as recorded, local)" if not n3339 else "mixed"),
            "support_note": "Text system log: curated events stored as artifacts; every line indexed as text."}
    if cur.dropped:
        meta["artifacts_dropped"] = cur.dropped
    return {"artifacts": cur.items, "text": text, "meta": meta, "doc_time": first,
            "entities": [("ip", x, x) for x in dict.fromkeys(cur.ips)]}
