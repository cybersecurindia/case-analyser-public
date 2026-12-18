"""Persistence on Linux: crontabs (/etc/crontab, /etc/cron.d/*, /etc/anacrontab, /var/spool/cron/crontabs/<user>,
/var/spool/cron/<user>), systemd unit files (/etc/systemd/system/**, ~/.config/systemd/user/**) and the system
time zone (/etc/timezone, /etc/localtime TZif) used to interpret local-time log lines.

One ``persistence.task`` artifact per cron job line (schedule, user, command); one ``persistence.autostart`` per
systemd unit with an ExecStart. Files carry no per-entry time (the file's modification time is when it last changed).
"""
from __future__ import annotations

import re
from typing import Optional

from . import art

_SPECIAL = re.compile(r"^@(reboot|yearly|annually|monthly|weekly|daily|midnight|hourly)\s+(.*)$")
_ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\s*=")


def kind_of(path: Optional[str], name: str) -> Optional[str]:
    p = (path or "").replace("\\", "/").lower()
    low = name.lower()
    if p.endswith("/etc/crontab") or low == "crontab" and "/etc/" in p:
        return "system_crontab"
    if "/etc/cron.d/" in p:
        return "system_crontab"
    if p.endswith("/etc/anacrontab"):
        return "anacrontab"
    if "/var/spool/cron/" in p and not low.startswith("."):
        return "user_crontab"
    if re.search(r"/(etc/systemd/system|\.config/systemd/user|lib/systemd/system)/", p) and \
            low.endswith((".service", ".timer", ".path", ".socket")):
        return "systemd_unit"
    if p.endswith("/etc/timezone"):
        return "timezone"
    if p.endswith("/etc/localtime"):
        return "localtime"
    return None


def crontab(text: str, name: str, path: Optional[str], kind: str, limit: int) -> dict:
    arts = []
    owner = None
    if kind == "user_crontab":
        owner = name
    for i, raw in enumerate(text.splitlines()):
        line = raw.strip()
        if not line or line.startswith("#") or _ENV.match(line):
            continue
        sched = user = cmd = None
        m = _SPECIAL.match(line)
        parts = line.split()
        if kind == "anacrontab":
            if len(parts) >= 4:
                sched, cmd = f"every {parts[0]} day(s), delay {parts[1]} min ({parts[2]})", " ".join(parts[3:])
        elif m:
            rest = m.group(2).split(None, 1) if kind == "system_crontab" else [None, m.group(2)]
            sched = "@" + m.group(1)
            user, cmd = (rest[0], rest[1] if len(rest) > 1 else "") if kind == "system_crontab" else (owner, m.group(2))
        elif len(parts) >= 6:
            sched = " ".join(parts[:5])
            if kind == "system_crontab":
                user, cmd = parts[5], " ".join(parts[6:])
            else:
                user, cmd = owner, " ".join(parts[5:])
        if not cmd:
            continue
        if len(arts) >= limit:
            break
        arts.append(art("persistence.task", None, f"cron ({user or '?'}, {sched}): {cmd[:200]}",
                        {"mechanism": "cron", "schedule": sched, "user": user, "command": cmd[:4000],
                         "file": path or name, "line": i + 1, "kind": kind,
                         "note": "no per-entry time; file modification time = last change"},
                        f"cron:{path or name}:{i + 1}", "cron"))
    return {"artifacts": arts, "text": text, "meta": {"os_artifact": "crontab", "cron_jobs": len(arts)}}


def systemd_unit(text: str, name: str, path: Optional[str]) -> Optional[dict]:
    kv: dict = {}
    sect = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            sect = line[1:-1]
            continue
        if "=" in line and not line.startswith(("#", ";")):
            k, _, v = line.partition("=")
            kv.setdefault(f"{sect}.{k.strip()}", v.strip())
    exe = kv.get("Service.ExecStart") or kv.get("Timer.OnCalendar") or kv.get("Path.PathChanged")
    if not exe and not kv:
        return None
    d = {"mechanism": "systemd", "unit": name, "file": path or name, "exec_start": kv.get("Service.ExecStart"),
         "user": kv.get("Service.User"), "description": kv.get("Unit.Description"),
         "wanted_by": kv.get("Install.WantedBy"), "on_calendar": kv.get("Timer.OnCalendar"),
         "restart": kv.get("Service.Restart")}
    return {"artifacts": [art("persistence.autostart", None, f"systemd unit {name}: {exe or '-'}"[:300], d,
                              f"systemd:{path or name}", "systemd")],
            "text": text, "meta": {"os_artifact": "systemd_unit"}}


def timezone(raw: bytes, kind: str, path: Optional[str]) -> Optional[dict]:
    zone = None
    if kind == "timezone":
        zone = raw.decode("utf-8", "replace").strip().splitlines()[0] if raw.strip() else None
    elif raw[:4] == b"TZif":
        tail = raw.rstrip(b"\n").rsplit(b"\n", 1)[-1].decode("ascii", "replace")
        zone = None
        posix = tail if tail and not tail.startswith("TZif") else None
        return {"artifacts": [art("os.event", None, f"System time zone (/etc/localtime): POSIX rule {posix or '?'}",
                                  {"event": "timezone", "posix_tz": posix, "file": path,
                                   "note": "TZif data; the zone NAME is the symlink target, not stored in the file"},
                                  f"tz:{path}", "timezone")],
                "text": f"TZif time zone file; POSIX footer: {posix}", "meta": {"os_artifact": "localtime"}}
    if not zone:
        return None
    return {"artifacts": [art("os.event", None, f"System time zone: {zone}",
                              {"event": "timezone", "zone": zone, "file": path}, f"tz:{path}", "timezone")],
            "text": f"System time zone: {zone}", "meta": {"os_artifact": "timezone", "timezone": zone}}
