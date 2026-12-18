"""Login records: wtmp / btmp / utmp (glibc ``struct utmp``, 384 bytes) and lastlog (``struct lastlog``, 292 bytes).

struct utmp (Linux, x86 / x86-64 / ARM, glibc with __WORDSIZE_TIME64_COMPAT32): ut_type int16 (+2 pad), ut_pid
int32, ut_line[32], ut_id[4], ut_user[32], ut_host[256], ut_exit {int16,int16}, ut_session int32,
ut_tv {int32 sec, int32 usec} (UTC), ut_addr_v6 int32[4], 20 unused bytes.
  * wtmp: logins (USER_PROCESS 7), logouts (DEAD_PROCESS 8, user empty - matched to the login by tty), boots
    (BOOT_TIME 2, user 'reboot'), shutdowns / run-level changes (RUN_LVL 1).
  * btmp: FAILED logins (written by login / sshd).
struct lastlog: ll_time int32 (UTC), ll_line[32], ll_host[256]; the record index is the UID (sparse file).
Big-endian 'struct utmp' (some non-x86 platforms) is detected by the ut_type range and handled.
"""
from __future__ import annotations

import ipaddress
import re
import struct
from typing import Optional

from ..os_common import iso, ok_ts
from . import art

UT_SIZE = 384
LL_SIZE = 292
TYPES = {0: "EMPTY", 1: "RUN_LVL", 2: "BOOT_TIME", 3: "NEW_TIME", 4: "OLD_TIME", 5: "INIT_PROCESS",
         6: "LOGIN_PROCESS", 7: "USER_PROCESS", 8: "DEAD_PROCESS", 9: "ACCOUNTING"}
NAME_RE = re.compile(r"^(wtmp|btmp|utmp|utmpx|wtmpx)([.-]\d+|-\d{8})?(\.\d+)?$")


def _z(b: bytes) -> str:
    return b.split(b"\0", 1)[0].decode("utf-8", "replace").strip()


def _addr(v: bytes) -> Optional[str]:
    if v == b"\0" * 16:
        return None
    if v[4:] == b"\0" * 12:
        return str(ipaddress.IPv4Address(v[:4]))
    try:
        return str(ipaddress.IPv6Address(v))
    except ValueError:
        return None


def kind_of(name: str, size: int, head: bytes) -> Optional[str]:
    low = name.lower()
    if low == "lastlog" and size and size % LL_SIZE == 0:
        return "lastlog"
    m = NAME_RE.match(low)
    if m and size and size % UT_SIZE == 0 and len(head) >= 4:
        for endian in ("<", ">"):
            t = struct.unpack_from(endian + "h", head, 0)[0]
            if 0 <= t <= 9:
                return m.group(1).rstrip("x")
    return None


def parse_utmp(data: bytes, name: str, kind: str, limit: int) -> dict:
    t0 = struct.unpack_from("<h", data, 0)[0] if len(data) >= 2 else 0
    e = "<" if 0 <= t0 <= 9 else ">"
    arts, lines = [], []
    open_by_line: dict = {}
    counts: dict = {}
    for i in range(len(data) // UT_SIZE):
        r = data[i * UT_SIZE:(i + 1) * UT_SIZE]
        typ, pid = struct.unpack_from(e + "hxxi", r, 0)
        line, uid, user, host = _z(r[8:40]), _z(r[40:44]), _z(r[44:76]), _z(r[76:332])
        _ex_term, _ex_exit, sess, sec, usec = struct.unpack_from(e + "hhiii", r, 332)
        addr = _addr(r[348:364])
        ts = ok_ts(sec + usec / 1e6) if sec else None
        tn = TYPES.get(typ, str(typ))
        counts[tn] = counts.get(tn, 0) + 1
        lines.append(f"{iso(ts) or '-'}  {tn:13s} {user:16s} {line:10s} {host} {addr or ''}".rstrip())
        if typ == 0 or len(arts) >= limit:
            continue
        d = {"record": i, "ut_type": tn, "user": user or None, "tty": line or None, "host": host or None,
             "ip": addr, "pid": pid, "session": sess or None, "id": uid or None, "log": name,
             "ts_basis": "ut_tv (UTC)"}
        if kind == "btmp":
            title, typ_, ev = f"Failed login: {user or '?'} on {line or '?'}" + (f" from {host}" if host else ""), \
                "os.logon", "failed_login"
        elif typ == 7:
            title, typ_, ev = f"Login: {user} on {line}" + (f" from {host}" if host else ""), "os.logon", "login"
            open_by_line[line] = len(arts)
        elif typ == 8:
            j = open_by_line.pop(line, None)
            if j is not None:
                d["login_record"] = arts[j]["data"].get("record")
                arts[j]["data"]["logout"] = iso(ts)
                if ts and arts[j]["ts"]:
                    arts[j]["data"]["duration_s"] = round(ts - arts[j]["ts"])
                d["user"] = arts[j]["data"].get("user")
            title, typ_, ev = f"Logout: {d.get('user') or '?'} on {line}", "os.logon", "logout"
        elif typ == 2:
            title, typ_, ev = f"System boot ({host or 'kernel ?'})", "os.event", "boot"
        elif typ == 1:
            what = "shutdown" if user == "shutdown" else "run-level change"
            title, typ_, ev = f"System {what} ({user or line})", "os.event", what.replace(" ", "_").replace("-", "_")
        else:
            continue
        d["event"] = ev
        arts.append(art(typ_, ts, title, d, f"{kind}:{name}:{i}", kind))
    meta = {"os_artifact": kind, "utmp_records": len(data) // UT_SIZE, "utmp_types": counts,
            "utmp_byte_order": "little" if e == "<" else "big", "trailing_bytes": len(data) % UT_SIZE or None}
    return {"artifacts": arts, "text": f"{kind} ({len(data) // UT_SIZE} records)\n" + "\n".join(lines), "meta": meta}


def parse_lastlog(data: bytes, name: str, limit: int) -> dict:
    arts, lines = [], []
    for uid in range(len(data) // LL_SIZE):
        r = data[uid * LL_SIZE:(uid + 1) * LL_SIZE]
        if r == b"\0" * LL_SIZE:
            continue
        sec = struct.unpack_from("<i", r, 0)[0]
        ts = ok_ts(sec)
        line, host = _z(r[4:36]), _z(r[36:292])
        lines.append(f"uid {uid}: {iso(ts) or '-'} {line} {host}")
        if len(arts) < limit:
            arts.append(art("os.logon", ts, f"Last login of UID {uid}: {line}" + (f" from {host}" if host else ""),
                            {"uid": uid, "tty": line, "host": host, "event": "last_login", "log": name,
                             "ts_basis": "lastlog ll_time (UTC)",
                             "note": "user name = UID's entry in /etc/passwd of the same system"},
                            f"lastlog:{name}:{uid}", "lastlog"))
    return {"artifacts": arts, "text": "lastlog\n" + "\n".join(lines),
            "meta": {"os_artifact": "lastlog", "lastlog_users": len(arts)}}
