"""Scheduled tasks: task XML files (System32\\Tasks), legacy .job files (Windows\\Tasks) and the registry TaskCache
(SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Schedule\\TaskCache).

Every task becomes one ``win.task`` artifact (persistence / execution). Times:
  * task XML RegistrationInfo/Date is written by the creating tool, usually WITHOUT a zone (local time) -> kept as
    ``registration_date_local``; with a zone suffix it is converted to UTC.
  * TaskCache DynamicInfo FILETIMEs (created / last run / last successful run) are UTC.
  * .job 'last run' is a SYSTEMTIME in LOCAL time -> ``last_run_local``.
A TaskCache Tree entry without its security descriptor (SD value) is flagged ``hidden_no_sd`` (a known technique to
hide a task from schtasks / Task Scheduler UI).
"""
from __future__ import annotations

import datetime as _dt
import re
import struct
from typing import Optional
from xml.etree import ElementTree as ET

from ._common import art, filetime, guid, iso, naive_iso, systemtime

SRC = "task"
NS_RE = re.compile(r"\{[^}]*\}")


def is_task_xml(head: bytes) -> bool:
    try:
        if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
            txt = head[:4096].decode("utf-16", "ignore")
        elif len(head) > 3 and head[1:2] == b"\0":
            txt = head[:4096].decode("utf-16-le", "ignore")
        else:
            txt = head[:4096].decode("utf-8", "ignore")
    except (UnicodeDecodeError, ValueError):
        return False
    return "<Task" in txt and "schemas.microsoft.com/windows/2004/02/mit/task" in txt


def _decode(b: bytes) -> str:
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16", "replace")
    if len(b) > 3 and b[1:2] == b"\0":
        return b.decode("utf-16-le", "replace")
    return b.decode("utf-8-sig", "replace")


def _strip(el):
    for e in el.iter():
        if isinstance(e.tag, str):
            e.tag = NS_RE.sub("", e.tag)
    return el


def _t(el, path) -> Optional[str]:
    x = el.find(path) if el is not None else None
    return (x.text or "").strip() or None if x is not None else None


def _iso_any(s: Optional[str]) -> tuple[Optional[float], Optional[str]]:
    """'2024-03-01T10:00:00(.fff)(Z|+05:30)' -> (utc epoch, None) or (None, local naive string)."""
    if not s:
        return None, None
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?$", s.strip())
    if not m:
        return None, s
    base = _dt.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")
    if m.group(3):
        z = m.group(3)
        off = 0 if z == "Z" else (1 if z[0] == "+" else -1) * (int(z[1:3]) * 60 + int(z[4:6]))
        return (base - _dt.timedelta(minutes=off)).replace(tzinfo=_dt.timezone.utc).timestamp(), None
    return None, base.strftime("%Y-%m-%d %H:%M:%S")


def parse_xml(data: bytes, name: str, path_hint: Optional[str] = None) -> Optional[dict]:
    txt = _decode(data)
    txt = re.sub(r"^\s*<\?xml[^>]*\?>", "", txt)
    if "<!DOCTYPE" in txt or "<!ENTITY" in txt:   # never expand entities
        return None
    try:
        root = _strip(ET.fromstring(txt))
    except ET.ParseError:
        return None
    if root.tag != "Task":
        return None
    ri = root.find("RegistrationInfo")
    uri = _t(ri, "URI") or (path_hint or name)
    reg_utc, reg_local = _iso_any(_t(ri, "Date"))
    actions = []
    for a in list(root.find("Actions") if root.find("Actions") is not None else []):
        if a.tag == "Exec":
            actions.append({"type": "exec", "command": _t(a, "Command"), "arguments": _t(a, "Arguments"),
                            "working_directory": _t(a, "WorkingDirectory")})
        elif a.tag == "ComHandler":
            actions.append({"type": "com", "class_id": _t(a, "ClassId"), "data": _t(a, "Data")})
        else:
            actions.append({"type": a.tag.lower()})
    triggers = []
    for tr in list(root.find("Triggers") if root.find("Triggers") is not None else []):
        d = {"type": tr.tag, "start": _t(tr, "StartBoundary"), "enabled": _t(tr, "Enabled"),
             "user": _t(tr, "UserId"), "delay": _t(tr, "Delay")}
        rep = tr.find("Repetition")
        if rep is not None:
            d["repeat_interval"] = _t(rep, "Interval")
        triggers.append({k: v for k, v in d.items() if v})
    pr = root.find("Principals/Principal")
    st = root.find("Settings")
    d = {"uri": uri, "author": _t(ri, "Author"), "description": _t(ri, "Description"),
         "registration_date_local": reg_local, "registration_date": iso(reg_utc),
         "user_id": _t(pr, "UserId"), "group_id": _t(pr, "GroupId"), "run_level": _t(pr, "RunLevel"),
         "logon_type": _t(pr, "LogonType"), "hidden": _t(st, "Hidden"), "enabled": _t(st, "Enabled"),
         "actions": actions, "triggers": triggers, "kind": "task_xml",
         "ts_basis": "RegistrationInfo/Date (UTC as written)" if reg_utc else None,
         "local_time_fields": ["registration_date_local"] if reg_local else None}
    cmd = "; ".join(" ".join(x for x in (a.get("command"), a.get("arguments")) if x) or a.get("class_id") or a["type"]
                    for a in actions)
    title = f"Scheduled task: {uri}" + (f" → {cmd[:200]}" if cmd else "")
    a = art("win.task", reg_utc, title, d, f"task:{uri}", SRC)
    lines = [title] + [f"  trigger: {t}" for t in triggers] + [f"  author: {d['author']}" if d["author"] else ""]
    return {"artifacts": [a], "text": "\n".join(x for x in lines if x) + "\n\n" + txt[:200_000],
            "meta": {"windows_artifact": "task_xml", "task_uri": uri}}


# ------------------------------------------------------------------ legacy .job (MS-TSCH fixed + variable sections)
def is_job(head: bytes, size: int, name: str) -> bool:
    return name.lower().endswith(".job") and len(head) >= 70 and struct.unpack_from("<H", head, 2)[0] == 1 \
        and struct.unpack_from("<H", head, 0)[0] in range(0x0400, 0x0A00)


def parse_job(data: bytes, name: str) -> Optional[dict]:
    if len(data) < 70:
        return None
    pv, fv = struct.unpack_from("<HH", data, 0)
    job_id = guid(data, 4)
    status, flags = struct.unpack_from("<II", data, 44)
    last_run = systemtime(data, 52)
    p = 68
    p += 2   # running instance count
    fields = []
    for _ in range(5):   # application, parameters, working directory, author, comment
        if p + 2 > len(data):
            break
        n = struct.unpack_from("<H", data, p)[0]
        p += 2
        s = data[p:p + n * 2].decode("utf-16-le", "replace").rstrip("\x00")
        p += n * 2
        fields.append(s)
    fields += [""] * (5 - len(fields))
    app, params, wd, author, comment = fields
    d = {"kind": "job", "application": app, "parameters": params, "working_directory": wd, "author": author,
         "comment": comment, "job_id": job_id, "product_version": "0x%04X" % pv, "status": "0x%08X" % status,
         "flags": "0x%08X" % flags, "last_run_local": naive_iso(last_run),
         "local_time_fields": ["last_run_local"] if last_run else None}
    title = f"Scheduled task (.job): {name} → {app} {params}".strip()
    return {"artifacts": [art("win.task", None, title, d, f"task:job:{name}", SRC)],
            "text": title + "\n" + "\n".join(x for x in fields if x),
            "meta": {"windows_artifact": "task_job"}}


# ------------------------------------------------------------------ registry TaskCache (SOFTWARE)
def _actions_blob(b: bytes) -> list[dict]:
    """TaskCache\\Tasks\\{id}\\Actions: u16 version, [u32 len + author], then action records (best effort)."""
    out = []
    if not isinstance(b, (bytes, bytearray)) or len(b) < 4:
        return out
    p = 2
    ver = struct.unpack_from("<H", b, 0)[0]

    def rstr():
        nonlocal p
        if p + 4 > len(b):
            raise IndexError
        n = struct.unpack_from("<I", b, p)[0]
        p += 4
        if n > 0x10000 or p + n > len(b):
            raise IndexError
        s = b[p:p + n].decode("utf-16-le", "replace").rstrip("\x00")
        p += n
        return s
    try:
        if ver >= 2:
            rstr()   # context / author principal id
        while p + 2 <= len(b) and len(out) < 32:
            magic = struct.unpack_from("<H", b, p)[0]
            p += 2
            if magic == 0x6666:
                rstr()   # action id
                cmd, args, wd = rstr(), rstr(), rstr()
                if ver >= 3:
                    p += 2
                out.append({"type": "exec", "command": cmd or None, "arguments": args or None,
                            "working_directory": wd or None})
            elif magic == 0x7777:
                rstr()
                clsid = guid(b, p)
                p += 16
                data = rstr()
                out.append({"type": "com", "class_id": clsid, "data": data or None})
            elif magic in (0x8888, 0x9999):
                out.append({"type": "email" if magic == 0x8888 else "message"})
                break
            else:
                break
    except (IndexError, struct.error):
        pass
    return out


def add_from_software(h, c) -> None:
    """Called by registry.parse_software."""
    base = "Microsoft\\Windows NT\\CurrentVersion\\Schedule\\TaskCache"
    tc = h.root.get(base)
    if tc is None:
        return
    tree: dict = {}

    def walk(k, path, depth=0):
        if depth > 20:
            return
        for s in k.subkeys():
            p = path + "\\" + s.name
            idv = s.val("Id")
            if isinstance(idv, str) and idv:
                tree[idv.upper()] = (p, s, s.value("SD") is not None, s.val("Index"))
            walk(s, p, depth + 1)
    tk = tc.subkey("Tree")
    if tk is not None:
        walk(tk, "")
    tasks = tc.subkey("Tasks")
    seen = set()
    for k in (tasks.subkeys() if tasks else []):
        gid = k.name.upper()
        seen.add(gid)
        path = k.val("Path") if isinstance(k.val("Path"), str) else None
        dyn = k.val("DynamicInfo")
        created = last_run = last_ok = None
        last_result = None
        if isinstance(dyn, bytes) and len(dyn) >= 28:
            created = filetime(dyn[4:12])
            last_run = filetime(dyn[12:20])
            last_result = struct.unpack_from("<I", dyn, 24)[0]
            if len(dyn) >= 36:
                last_ok = filetime(dyn[28:36])
        tr = tree.get(gid)
        acts = _actions_blob(k.val("Actions"))
        d = {"kind": "taskcache", "task_id": gid, "path": path or (tr[0] if tr else None),
             "uri": k.val("URI") if isinstance(k.val("URI"), str) else None,
             "author": k.val("Author") if isinstance(k.val("Author"), str) else None,
             "description": k.val("Description") if isinstance(k.val("Description"), str) else None,
             "registration_date_local": k.val("Date") if isinstance(k.val("Date"), str) else None,
             "created": iso(created), "last_run": iso(last_run), "last_successful_run": iso(last_ok),
             "last_action_result": "0x%08X" % last_result if last_result is not None else None,
             "actions": acts, "key_last_written": iso(k.last_written),
             "in_tree": bool(tr), "hidden_no_sd": (tr is not None and not tr[2]) or None,
             "ts_basis": "DynamicInfo registration/creation time (UTC)" if created else "key last written"}
        cmd = "; ".join(" ".join(x for x in (a.get("command"), a.get("arguments")) if x) or a.get("class_id") or
                        a["type"] for a in acts)
        title = f"Scheduled task (TaskCache): {d['path'] or gid}" + (f" → {cmd[:200]}" if cmd else "")
        if d["hidden_no_sd"]:
            title += " [no SD - hidden from task listing]"
        c.add("win.task", created or k.last_written, title, d, f"{base}\\Tasks\\{k.name}")
        if last_run:
            c.lines.append(f"{iso(last_run)}  task last run: {d['path'] or gid}")
    for gid, (p, k, has_sd, _idx) in tree.items():
        if gid in seen:
            continue
        c.add("win.task", k.last_written, f"Scheduled task (Tree only, no Tasks entry): {p}",
              {"kind": "taskcache_tree", "task_id": gid, "path": p, "hidden_no_sd": (not has_sd) or None,
               "key_last_written": iso(k.last_written), "ts_basis": "key last written"},
              f"{base}\\Tree{p}")
