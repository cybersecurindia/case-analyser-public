"""Package install / remove history (``program.install``).

  * apt   /var/log/apt/history.log: 'Start-Date: 2024-03-05  10:00:00' blocks with Commandline, Requested-By,
          Install / Upgrade / Remove / Purge lists. LOCAL time (no zone) -> ``time_local``.
  * dpkg  /var/log/dpkg.log: '2024-03-05 10:00:00 install|upgrade|remove|purge pkg:arch old new' - LOCAL time.
  * yum   /var/log/yum.log 'Mar 05 10:00:00 Installed: pkg' (no year) / dnf.rpm.log ISO with zone (UTC converted).
  * dnf   /var/lib/dnf/history.sqlite (trans + trans_item + rpm): transaction begin/end are Unix seconds (UTC),
          command line, login user id.
  * yum   /var/lib/yum/history/history-*.sqlite (trans_beg / trans_end / trans_cmdline / trans_data_pkgs /
          pkgtups): Unix seconds (UTC).
"""
from __future__ import annotations

import re
from typing import Optional

from ..os_common import cols, iso, ok_ts, tables
from . import art

_APT_PKG = re.compile(r"([^\s,()]+?)(?::(\w+))? \(([^)]*)\)")
_DPKG = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (install|upgrade|remove|purge|trigproc|configure) (\S+) (\S+) (\S+)")
_YUM = re.compile(r"^(\w{3} \d\d \d\d:\d\d:\d\d) (Installed|Updated|Erased|Removed|Upgraded): (\S+)")
_DNFRPM = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)([+-]\d{4}|Z) SUBDEBUG (Installed|Upgrade|Upgraded|Erase|"
                     r"Removed|Reinstall|Downgrade): (\S+)")


def kind_of(name: str, path: Optional[str], head: bytes) -> Optional[str]:
    low = name.lower()
    p = (path or "").replace("\\", "/").lower()
    h = head[:4096].decode("utf-8", "replace")
    if re.match(r"^history\.log(\.\d+)?$", low) and ("Start-Date:" in h or "/apt/" in p):
        return "apt"
    if re.match(r"^dpkg\.log(\.\d+)?$", low):
        return "dpkg"
    if re.match(r"^yum\.log([.-]\d+)?$", low):
        return "yum_log"
    if re.match(r"^dnf\.rpm\.log(\.\d+)?$", low):
        return "dnf_rpm_log"
    return None


def apt_history(text: str, name: str, limit: int) -> dict:
    arts = []
    for block in re.split(r"\n\s*\n", text):
        kv = {}
        for line in block.splitlines():
            k, _, v = line.partition(": ")
            if k and v:
                kv[k.strip()] = v.strip()
        start = kv.get("Start-Date")
        if not start:
            continue
        start = re.sub(r"\s+", " ", start)
        for action in ("Install", "Upgrade", "Remove", "Purge", "Downgrade", "Reinstall"):
            for m in _APT_PKG.finditer(kv.get(action, "")):
                if len(arts) >= limit:
                    break
                pkg, arch, ver = m.groups()
                arts.append(art("program.install", None, f"apt {action.lower()}: {pkg} {ver}",
                                {"manager": "apt", "action": action.lower(), "package": pkg, "arch": arch,
                                 "version": ver, "command_line": kv.get("Commandline"),
                                 "requested_by": kv.get("Requested-By"), "time_local": start,
                                 "end_local": re.sub(r"\s+", " ", kv.get("End-Date", "")) or None,
                                 "local_time_fields": ["time_local", "end_local"], "log": name},
                                f"apt:{name}:{start}:{pkg}", "apt"))
    return {"artifacts": arts, "text": text, "meta": {"os_artifact": "apt_history", "package_events": len(arts)}}


def dpkg_log(text: str, name: str, limit: int) -> dict:
    arts = []
    for i, line in enumerate(text.splitlines()):
        m = _DPKG.match(line)
        if not m or m.group(2) in ("trigproc", "configure") or len(arts) >= limit:
            continue
        t, action, pkg, old, new = m.groups()
        arts.append(art("program.install", None, f"dpkg {action}: {pkg} {new if new != '<none>' else old}",
                        {"manager": "dpkg", "action": action, "package": pkg.split(":")[0],
                         "arch": pkg.split(":")[1] if ":" in pkg else None, "old_version": old, "version": new,
                         "time_local": t, "local_time_fields": ["time_local"], "log": name, "line": i + 1},
                        f"dpkg:{name}:{i + 1}", "dpkg"))
    return {"artifacts": arts, "text": text, "meta": {"os_artifact": "dpkg_log", "package_events": len(arts)}}


def yum_log(text: str, name: str, kind: str, limit: int) -> dict:
    import datetime as _dt
    arts = []
    for i, line in enumerate(text.splitlines()):
        if len(arts) >= limit:
            break
        if kind == "yum_log":
            m = _YUM.match(line)
            if not m:
                continue
            t, action, pkg = m.groups()
            ts, tl = None, t
        else:
            m = _DNFRPM.match(line)
            if not m:
                continue
            t, z, action, pkg = m.groups()
            base = _dt.datetime.strptime(t, "%Y-%m-%dT%H:%M:%S")
            off = 0 if z == "Z" else (1 if z[0] == "+" else -1) * (int(z[1:3]) * 60 + int(z[3:5]))
            ts, tl = (base - _dt.timedelta(minutes=off)).replace(tzinfo=_dt.timezone.utc).timestamp(), None
        arts.append(art("program.install", ts, f"{'yum' if kind == 'yum_log' else 'dnf'} {action.lower()}: {pkg}",
                        {"manager": "yum" if kind == "yum_log" else "dnf", "action": action.lower(), "package": pkg,
                         "time_local": tl, "local_time_fields": ["time_local"] if tl else None, "log": name,
                         "line": i + 1}, f"{kind}:{name}:{i + 1}", kind))
    return {"artifacts": arts, "text": text, "meta": {"os_artifact": kind, "package_events": len(arts)}}


def is_rpm_history(tset: set) -> Optional[str]:
    if {"trans", "trans_item", "rpm", "item"} <= tset:
        return "dnf"
    if {"trans_beg", "trans_data_pkgs", "pkgtups"} <= tset:
        return "yum"
    return None


def rpm_history(conn, kind: str, name: str, limit: int) -> dict:
    arts = []
    if kind == "dnf":
        tc = cols(conn, "trans")
        q = ("SELECT t.id, t.dt_begin, t.dt_end, " + ("t.cmdline" if "cmdline" in tc else "NULL") + ", " +
             ("t.user_id" if "user_id" in tc else "NULL") + ", r.name, r.version, r.release, r.arch, ti.action "
             "FROM trans t JOIN trans_item ti ON ti.trans_id = t.id JOIN rpm r ON r.item_id = ti.item_id "
             "ORDER BY t.id")
        acts = {1: "install", 2: "downgrade", 3: "downgraded", 4: "obsolete", 5: "obsoleted", 6: "upgrade",
                7: "upgraded", 8: "remove", 9: "reinstall", 10: "reinstalled", 11: "reason change"}
        for tid, b, e, cmd, uid, n, v, r, a, act in conn.execute(q):
            if len(arts) >= limit:
                break
            an = acts.get(act, str(act))
            arts.append(art("program.install", ok_ts(b), f"dnf {an}: {n}-{v}-{r}.{a}",
                            {"manager": "dnf", "action": an, "package": n, "version": f"{v}-{r}", "arch": a,
                             "transaction": tid, "command_line": cmd, "login_uid": uid,
                             "end": iso(ok_ts(e)),
                             "ts_basis": "transaction begin (UTC)", "database": name},
                            f"dnf:{name}:{tid}:{n}", "dnf"))
    else:
        cmd = {}
        if "trans_cmdline" in tables(conn):
            cmd = dict(conn.execute("SELECT tid, cmdline FROM trans_cmdline"))
        q = ("SELECT b.tid, b.timestamp, b.loginuid, p.name, p.version, p.release, p.arch, d.state "
             "FROM trans_beg b JOIN trans_data_pkgs d ON d.tid = b.tid JOIN pkgtups p ON p.pkgtupid = d.pkgtupid "
             "ORDER BY b.tid")
        for tid, ts, uid, n, v, r, a, st in conn.execute(q):
            if len(arts) >= limit:
                break
            arts.append(art("program.install", ok_ts(ts), f"yum {str(st).lower()}: {n}-{v}-{r}.{a}",
                            {"manager": "yum", "action": str(st).lower(), "package": n, "version": f"{v}-{r}",
                             "arch": a, "transaction": tid, "command_line": cmd.get(tid), "login_uid": uid,
                             "ts_basis": "transaction begin (UTC)", "database": name},
                            f"yum:{name}:{tid}:{n}", "yum"))
    lines = [a["title"] for a in arts]
    return {"artifacts": arts, "text": f"{kind} transaction history\n" + "\n".join(lines),
            "meta": {"os_artifact": f"{kind}_history", "package_events": len(arts)}}
