"""Windows artifact examination (artifacts written by analyser/extract/parsers/windows).

All Windows artifacts have a locator starting with ``win:`` and a type starting with ``win.``. Every list endpoint
accepts ``evidence_id`` (several machines / images in one case are examined separately).

  GET /api/cases/{c}/windows/summary          per evidence: SYSTEM PROFILE (computer name, OS, install date, owner,
                                              time zone, users, IPs, last shutdown), artifact counts per family,
                                              artifact source files
  GET /api/cases/{c}/windows/timezones        recorded Windows time zones (for case time-zone handling)
  GET /api/cases/{c}/windows/artifacts        any Windows artifact family/type with text filter + type facets
  GET /api/cases/{c}/windows/usb              USB devices merged by serial: SYSTEM USBSTOR/USB + MountedDevices drive
                                              letters + per-user MountPoints2 + portable-device volume names + event
                                              log connections (DERIVED join, every source listed)
  GET /api/cases/{c}/windows/execution        program execution merged per executable: Prefetch, Amcache, UserAssist,
                                              BAM, SRUM (DERIVED grouping by file name)
  GET /api/cases/{c}/windows/file-access      file/folder access: LNK, Jump Lists, ShellBags, RecentDocs/Open-Save MRU
  GET /api/cases/{c}/windows/events           curated event-log events (category / event id / channel facets)
  GET /api/cases/{c}/windows/evtx/{item_id}   ALL records of one .evtx item, parsed on demand from the stored native
                                              (event id / provider / level facets, text filter, paging)

Families added by the os-artifacts work: execution also lists ShimCache (its time is the FILE's last-modified time,
never used as a 'seen' time), usb also merges setupapi.dev.log first installs and EMDMgmt / Partition-1006 volume
serials, and three new families: persistence (autoruns, scheduled tasks, WMI), remote_access (AnyDesk / TeamViewer /
RDP client), activity (Timeline, PowerShell history, Defender logs).

Ingest finalise converts NetworkList profile times (Windows records them in LOCAL time) to UTC with the SYSTEM
hive's time-zone rules of the same evidence; the converted values are labelled derived and the step is audited.
The same conversion applies to the '<x>_local' fields of win.setupapi, win.task and win.remote_access (TeamViewer
log lines).
"""
from __future__ import annotations

import collections
import datetime as _dt
import io
import json
import re
import threading

from fastapi import APIRouter, HTTPException, Request

from analyser.api.state import state_of
from analyser.api.util import iso

router = APIRouter()

WIN = "a.type LIKE 'win.%'"
MAX_PAGE = 1000
FAMILIES = {
    "system": ["win.system", "win.user", "win.network.interface", "win.mounted_device", "win.mountpoint"],
    "usb": ["win.usb", "win.mounted_device", "win.mountpoint", "win.setupapi"],
    "execution": ["win.prefetch", "win.amcache", "win.userassist", "win.bam", "win.srum.app", "win.shimcache"],
    "file_access": ["win.lnk", "win.jumplist", "win.shellbag", "win.mru", "win.typed_url"],
    "programs": ["win.program.installed", "win.autorun"],
    "events": ["win.event", "win.evtx.record"],
    "deleted": ["win.recycle", "win.usn"],
    "network": ["win.network.interface", "win.network.profile", "win.srum.network"],
    # --- os-artifacts
    "persistence": ["win.autorun", "win.task", "win.wmi"],
    "remote_access": ["win.remote_access"],
    "activity": ["win.activity", "win.powershell_history", "win.defender"],
}
TYPE_LABEL = {
    "win.system": "System facts", "win.user": "User accounts", "win.usb": "USB devices",
    "win.mounted_device": "Mounted devices", "win.mountpoint": "User mount points", "win.network.interface":
    "Network interfaces", "win.network.profile": "Network profiles (Wi-Fi)", "win.program.installed":
    "Installed programs", "win.autorun": "Autorun entries", "win.bam": "BAM (last execution)",
    "win.userassist": "UserAssist", "win.amcache": "Amcache", "win.prefetch": "Prefetch", "win.srum.app":
    "SRUM app usage", "win.srum.network": "SRUM network usage", "win.mru": "MRU lists", "win.typed_url": "Typed URLs",
    "win.shellbag": "ShellBags", "win.lnk": "LNK shortcuts", "win.jumplist": "Jump Lists", "win.recycle":
    "Recycle Bin", "win.usn": "USN journal", "win.event": "Event log (curated)", "win.evtx.record": "Event log (all)",
    # --- os-artifacts
    "win.shimcache": "ShimCache (AppCompatCache)", "win.activity": "Windows Timeline", "win.task": "Scheduled tasks",
    "win.defender": "Microsoft Defender logs", "win.remote_access": "Remote access (AnyDesk / TeamViewer / RDP)",
    "win.wmi": "WMI persistence (best effort)", "win.powershell_history": "PowerShell console history",
    "win.setupapi": "setupapi device installs",
}
DERIVED_NOTE = ("Rows from several Windows artifacts are grouped by matching values (device serial, "
                "executable name, volume GUID). Each row lists the artifacts it came from; verify before relying on it.")
ACOLS = "a.id, a.item_id, a.type, a.ts, a.title, a.data, a.locator, i.name, i.evidence_id, i.vpath"


def _d(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except (ValueError, TypeError):
        return {}
    return v if isinstance(v, dict) else {}


def _user_from_vpath(vpath: str) -> str | None:
    m = re.search(r"/(?:Users|Documents and Settings)/([^/!]+)/", vpath or "", re.I)
    return m.group(1) if m else None


def _row(r) -> dict:
    d = _d(r[5])
    return {"artifact_id": r[0], "item_id": r[1], "type": r[2], "ts": iso(r[3]), "title": r[4], "data": d,
            "locator": r[6], "item_name": r[7], "evidence_id": r[8], "vpath": r[9],
            "user": d.get("user") or _user_from_vpath(r[9])}


def _ev(evidence_id, alias="i") -> tuple[str, list]:
    return ("", []) if evidence_id is None else (f" AND {alias}.evidence_id = ?", [evidence_id])


def _page(page, page_size) -> tuple[int, int]:
    return max(1, page or 1), min(MAX_PAGE, max(1, page_size or 200))


def _types_in(types) -> tuple[str, list]:
    return "a.type IN (%s)" % ",".join("?" * len(types)), list(types)


def _q(q: str | None) -> tuple[str, list]:
    if not q:
        return "", []
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return " AND (a.title LIKE ? ESCAPE '\\' OR a.data LIKE ? ESCAPE '\\')", [like, like]


# ======================================================================= summary / profile
def _profile(con, ev_id: int) -> dict:
    p: dict = {"users": [], "ip_addresses": [], "alternatives": {}}
    rows = con.execute(f"SELECT {ACOLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE i.evidence_id = ? "
                       "AND a.type IN ('win.system', 'win.user', 'win.network.interface') ORDER BY a.item_id, a.id",
                       (ev_id,)).fetchall()
    users: dict = {}
    for r in rows:
        x = _row(r)
        d = x["data"]
        src = {"artifact_id": x["artifact_id"], "item_id": x["item_id"], "item_name": x["item_name"]}
        if x["type"] == "win.system":
            k = d.get("kind")
            key = {"computer_name": "computer_name", "os": "os", "install_date": "install_date",
                   "registered_owner": "registered_owner", "timezone": "timezone", "shutdown": "last_shutdown"}.get(k)
            if not key:
                continue
            val = d.get(k) if k not in ("shutdown",) else d.get("shutdown_time")
            if key == "last_shutdown":
                if p.get(key) and (p[key]["value"] or "") >= (val or ""):
                    continue
            elif key in p:
                p["alternatives"][key] = p["alternatives"].get(key, 1) + 1
                continue
            p[key] = {"value": val, **src}
        elif x["type"] == "win.user":
            name = d.get("username") or d.get("sid")
            if not name:
                continue
            u = users.setdefault(name.lower(), {"username": name, "sources": []})
            for f in ("rid", "sid", "full_name", "last_login", "login_count", "password_last_set", "account_created",
                      "disabled", "profile_path", "last_load", "failed_login_count"):
                if d.get(f) is not None and u.get(f) is None:
                    u[f] = d[f]
            u["sources"].append({**src, "hive": d.get("source_hive")})
        elif x["type"] == "win.network.interface" and d.get("ip_address"):
            p["ip_addresses"].append({"ip": d["ip_address"], "interface": d.get("name") or d.get("interface_guid"),
                                      "lease_obtained": d.get("lease_obtained"), **src})
    sys_ids = {"system", "localservice", "networkservice"}
    p["users"] = sorted((u for k, u in users.items() if k not in sys_ids),
                        key=lambda u: (u.get("rid") is None, u.get("rid") or 0, u["username"].lower()))
    return p


def summary(con, evidence_id: int | None = None) -> dict:
    evs = {r[0]: {"evidence_id": r[0], "label": r[1], "custodian": r[2]} for r in con.execute(
        "SELECT e.id, e.label, c.name FROM evidence e LEFT JOIN custodians c ON c.id = e.custodian_id")}
    ew, ep = _ev(evidence_id)
    counts: dict = collections.defaultdict(dict)
    span: dict = {}
    for ev, typ, n, lo, hi in con.execute(f"SELECT i.evidence_id, a.type, COUNT(*), MIN(a.ts), MAX(a.ts) FROM artifacts a "
                                          f"JOIN items i ON i.id = a.item_id WHERE {WIN}{ew} GROUP BY 1, 2", ep):
        counts[ev][typ] = n
        s = span.setdefault(ev, [None, None])
        if lo is not None:
            s[0] = lo if s[0] is None else min(s[0], lo)
        if hi is not None:
            s[1] = hi if s[1] is None else max(s[1], hi)
    out = []
    for ev_id in sorted(counts):
        sources = [{"item_id": r[0], "name": r[1], "vpath": r[2], "kind": _d(r[3]).get("windows_artifact"),
                    "hive_type": _d(r[3]).get("hive_type"), "artifacts": r[4]} for r in con.execute(
            "SELECT i.id, i.name, i.vpath, i.meta, COUNT(a.id) FROM items i JOIN artifacts a ON a.item_id = i.id "
            f"WHERE i.evidence_id = ? AND {WIN} GROUP BY i.id ORDER BY i.vpath LIMIT 2000", (ev_id,))]
        fam = {f: sum(counts[ev_id].get(t, 0) for t in ts) for f, ts in FAMILIES.items()}
        out.append({**evs.get(ev_id, {"evidence_id": ev_id}), "profile": _profile(con, ev_id),
                    "counts": counts[ev_id], "families": fam, "sources": sources,
                    "artifacts": sum(counts[ev_id].values()), "first": iso(span[ev_id][0]),
                    "last": iso(span[ev_id][1])})
    return {"evidences": out, "total_artifacts": sum(e["artifacts"] for e in out), "type_labels": TYPE_LABEL}


@router.get("/cases/{c}/windows/summary")
def get_summary(c: str, request: Request, evidence_id: int | None = None):
    with state_of(request).ro(c) as case:
        return summary(case.db, evidence_id)


@router.get("/cases/{c}/windows/timezones")
def get_timezones(c: str, request: Request):
    """Time zones recorded in SYSTEM hives (TimeZoneInformation), per evidence — for case time-zone handling."""
    with state_of(request).ro(c) as case:
        rows = case.db.execute(f"SELECT {ACOLS}, e.label FROM artifacts a JOIN items i ON i.id = a.item_id "
                               "JOIN evidence e ON e.id = i.evidence_id WHERE a.type = 'win.system' AND "
                               "json_extract(a.data, '$.kind') = 'timezone' ORDER BY i.evidence_id, a.id").fetchall()
    out = []
    for r in rows:
        x = _row(r)
        out.append({"evidence_id": x["evidence_id"], "evidence_label": r[10], "item_id": x["item_id"],
                    "artifact_id": x["artifact_id"], "vpath": x["vpath"], "timezone": x["data"].get("timezone")})
    return {"timezones": out, "basis": "SYSTEM hive ControlSet\\Control\\TimeZoneInformation (as recorded)"}


# ======================================================================= generic artifacts
@router.get("/cases/{c}/windows/artifacts")
def get_artifacts(c: str, request: Request, family: str | None = None, type: str | None = None,
                  q: str | None = None, evidence_id: int | None = None, sort: str = "ts", page: int = 1,
                  page_size: int = 200):
    page, page_size = _page(page, page_size)
    if type:
        types = [t for t in type.split(",") if t.startswith("win.")]
    elif family:
        types = FAMILIES.get(family)
        if types is None:
            raise HTTPException(400, f"unknown family: {family}")
    else:
        types = list(TYPE_LABEL)
    tw, tp = _types_in(types)
    ew, ep = _ev(evidence_id)
    qw, qp = _q(q)
    order = {"ts": "a.ts IS NULL, a.ts", "-ts": "a.ts IS NULL, a.ts DESC", "title": "a.title COLLATE NOCASE"}.get(sort, "a.ts")
    with state_of(request).ro(c) as case:
        con = case.db
        where = f"{tw}{ew}{qw}"
        total = con.execute(f"SELECT COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {where}",
                            tp + ep + qp).fetchone()[0]
        rows = con.execute(f"SELECT {ACOLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {where} "
                           f"ORDER BY {order}, a.id LIMIT ? OFFSET ?",
                           tp + ep + qp + [page_size, (page - 1) * page_size]).fetchall()
        ft, fp = _types_in(types)
        facets = [{"value": t, "label": TYPE_LABEL.get(t, t), "count": n} for t, n in con.execute(
            f"SELECT a.type, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {ft}{ew} GROUP BY 1 "
            "ORDER BY 2 DESC", fp + ep)]
    return {"rows": [_row(r) for r in rows], "total": total, "page": page, "page_size": page_size,
            "facets": {"type": facets}}


# ======================================================================= USB devices
def _norm_serial(s) -> str:
    s = str(s or "").strip().lower()
    return re.sub(r"&\d$", "", s) if s[1:2] != "&" else s


@router.get("/cases/{c}/windows/usb")
def get_usb(c: str, request: Request, evidence_id: int | None = None):
    ew, ep = _ev(evidence_id)
    with state_of(request).ro(c) as case:
        con = case.db
        rows = [_row(r) for r in con.execute(
            f"SELECT {ACOLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE (a.type IN ('win.usb', "
            f"'win.mountpoint', 'win.mounted_device', 'win.setupapi') OR (a.type = 'win.event' AND "
            f"json_extract(a.data, '$.category') = 'usb')){ew} ORDER BY a.ts", ep)]
    devs: dict = {}
    by_guid: dict = collections.defaultdict(list)
    labels: dict = collections.defaultdict(set)
    events: dict = collections.defaultdict(list)
    vserials: dict = collections.defaultdict(set)      # os-artifacts: EMDMgmt / Partition 1006 VBR volume serials
    setup_first: dict = {}                              # os-artifacts: setupapi.dev.log first install (LOCAL time)
    extra_src: dict = collections.defaultdict(list)
    for x in rows:
        d = x["data"]
        src = {"artifact_id": x["artifact_id"], "item_id": x["item_id"], "type": x["type"], "title": x["title"],
               "ts": x["ts"], "item_name": x["item_name"]}
        if x["type"] == "win.usb":
            key = (x["evidence_id"], _norm_serial(d.get("serial")))
            dv = devs.get(key)
            if dv is None:
                dv = devs[key] = {"evidence_id": x["evidence_id"], "serial": d.get("serial"), "sources": [],
                                  "drive_letters": [], "volume_guids": [], "users": [], "volume_names": [],
                                  "events": []}
            for f in ("friendly_name", "vendor", "product", "revision", "vid", "pid", "bus", "device_class",
                      "first_install", "first_connected", "last_connected", "last_removal", "parent_id_prefix"):
                if d.get(f) and not dv.get(f):
                    dv[f] = d[f]
            for f in ("first_connected",):
                if d.get(f) and d[f] < dv.get(f, "9"):
                    dv[f] = d[f]
            for f in ("last_connected", "last_removal"):
                if d.get(f) and d[f] > dv.get(f, ""):
                    dv[f] = d[f]
            for f in ("drive_letters", "volume_guids"):
                for v in d.get(f) or []:
                    if v not in dv[f]:
                        dv[f].append(v)
            dv["sources"].append(src)
        elif x["type"] == "win.mountpoint" and d.get("volume_guid"):
            by_guid[(x["evidence_id"], d["volume_guid"].upper())].append(
                {"user": x["user"], "key_last_written": d.get("key_last_written"), **src})
        elif x["type"] == "win.mounted_device" and d.get("kind") == "portable_device" and d.get("serial"):
            labels[(x["evidence_id"], _norm_serial(d["serial"]))].add(d.get("friendly_name") or "")
        elif x["type"] == "win.mounted_device" and d.get("kind") == "emdmgmt" and d.get("serial"):
            k_ = (x["evidence_id"], _norm_serial(d["serial"]))
            labels[k_].add(d.get("volume_label") or "")
            vserials[k_].add(d.get("volume_serial") or "")
            extra_src[k_].append(src)
        elif x["type"] == "win.setupapi" and d.get("serial"):
            k_ = (x["evidence_id"], _norm_serial(d["serial"]))
            if d.get("first_install_local"):
                setup_first[k_] = min(setup_first.get(k_) or "9", d["first_install_local"])
            extra_src[k_].append(src)
        elif x["type"] == "win.event":
            ser = _norm_serial(d.get("serial"))
            if ser:
                events[(x["evidence_id"], ser)].append(src)
                if d.get("volume_serial"):
                    vserials[(x["evidence_id"], ser)].add(d["volume_serial"])
    for key, dv in devs.items():
        for g in dv["volume_guids"]:
            for m in by_guid.get((key[0], g.upper()), []):
                dv["users"].append({"user": m["user"], "last_mounted": m["key_last_written"],
                                    "artifact_id": m["artifact_id"], "item_id": m["item_id"]})
        dv["volume_names"] = sorted(x for x in labels.get(key, ()) if x)
        dv["volume_serials"] = sorted(x for x in vserials.get(key, ()) if x)
        if setup_first.get(key):
            dv["setupapi_first_install_local"] = setup_first[key]
        dv["sources"].extend(extra_src.get(key, [])[:20])
        evs = events.get(key, [])
        dv["events"] = evs[:200]
        dv["event_count"] = len(evs)
        if evs:
            tss = [e["ts"] for e in evs if e["ts"]]
            if tss:
                dv["events_first"], dv["events_last"] = min(tss), max(tss)
        dv["name"] = dv.get("friendly_name") or " ".join(x for x in (dv.get("vendor"), dv.get("product")) if x) \
            or f"VID_{dv.get('vid')} PID_{dv.get('pid')}"
    out = sorted(devs.values(), key=lambda v: v.get("last_connected") or "", reverse=True)
    return {"devices": out, "derived": True, "basis": DERIVED_NOTE}


# ======================================================================= program execution
EXEC_TYPES = ["win.prefetch", "win.amcache", "win.userassist", "win.bam", "win.srum.app", "win.shimcache"]
EXEC_LABEL = {"win.prefetch": "Prefetch", "win.amcache": "Amcache", "win.userassist": "UserAssist", "win.bam": "BAM",
              "win.srum.app": "SRUM", "win.shimcache": "ShimCache"}
NO_SEEN_TIME = {"win.shimcache"}   # ts = file last-modified time, not a time the program was seen / run


def _exe_key(d: dict) -> str | None:
    n = d.get("executable") or d.get("name") or ""
    p = d.get("path") or d.get("app") or d.get("executable_path") or ""
    n = n or re.split(r"[\\/]", p)[-1]
    n = n.strip().lower()
    return n or None


@router.get("/cases/{c}/windows/execution")
def get_execution(c: str, request: Request, q: str | None = None, source: str | None = None,
                  evidence_id: int | None = None, limit: int = 2000):
    types = [t for t in EXEC_TYPES if not source or EXEC_LABEL[t].lower() == source.lower() or t == source]
    if not types:
        raise HTTPException(400, f"unknown source: {source}")
    tw, tp = _types_in(types)
    ew, ep = _ev(evidence_id)
    qw, qp = _q(q)
    with state_of(request).ro(c) as case:
        rows = case.db.execute(f"SELECT {ACOLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {tw}{ew}{qw} "
                               "ORDER BY a.ts", tp + ep + qp).fetchall()
    groups: dict = {}
    facets = collections.Counter()
    for r in rows:
        x = _row(r)
        d = x["data"]
        k = _exe_key(d)
        if not k:
            continue
        facets[EXEC_LABEL[x["type"]]] += 1
        g = groups.get((x["evidence_id"], k))
        if g is None:
            g = groups[(x["evidence_id"], k)] = {"name": d.get("executable") or d.get("name") or k, "key": k,
                                                 "evidence_id": x["evidence_id"], "sources": {}, "paths": [],
                                                 "users": [], "sha1": None, "run_count": None, "first": None,
                                                 "last": None, "artifacts": [], "artifact_count": 0,
                                                 "srum_records": 0}
        lbl = EXEC_LABEL[x["type"]]
        g["sources"][lbl] = g["sources"].get(lbl, 0) + 1
        path = d.get("executable_path") or d.get("path") or d.get("app")
        if path and path not in g["paths"] and len(g["paths"]) < 10:
            g["paths"].append(path)
        u = x["user"] or d.get("user_sid")
        if u and u not in g["users"]:
            g["users"].append(u)
        if d.get("sha1") and not g["sha1"]:
            g["sha1"] = d["sha1"]
        rc = d.get("run_count")
        if isinstance(rc, int) and x["type"] in ("win.prefetch", "win.userassist"):
            g["run_count"] = max(g["run_count"] or 0, rc)
        if x["ts"] and x["type"] not in NO_SEEN_TIME:
            g["first"] = x["ts"] if g["first"] is None else min(g["first"], x["ts"])
            g["last"] = x["ts"] if g["last"] is None else max(g["last"], x["ts"])
        g["artifact_count"] += 1
        if x["type"] == "win.srum.app":
            g["srum_records"] += 1
            if g["srum_records"] > 3:
                continue
        if len(g["artifacts"]) < 60:
            g["artifacts"].append({"artifact_id": x["artifact_id"], "item_id": x["item_id"], "type": x["type"],
                                   "source": lbl, "ts": x["ts"], "title": x["title"], "item_name": x["item_name"],
                                   "user": u, "ts_basis": d.get("ts_basis")})
    out = sorted(groups.values(), key=lambda g: g["last"] or "", reverse=True)
    for g in out:
        g["sources"] = [{"source": k, "count": v} for k, v in g["sources"].items()]
    return {"programs": out[:max(1, min(limit, 20000))], "total": len(out), "derived": True, "basis": DERIVED_NOTE,
            "facets": {"source": [{"value": k, "count": v} for k, v in facets.most_common()]}}


# ======================================================================= file / folder access
FA_TYPES = ["win.lnk", "win.jumplist", "win.shellbag", "win.mru"]
FA_LABEL = {"win.lnk": "LNK", "win.jumplist": "Jump List", "win.shellbag": "ShellBag", "win.mru": "MRU"}


def _fa_row(x: dict) -> dict:
    d = x["data"]
    path = (d.get("target_path") or d.get("path") or d.get("name") or d.get("query") or d.get("command") or
            d.get("application") or "")
    detail = []
    for k, lbl in (("arguments", "args"), ("volume_serial", "volume serial"), ("volume_label", "label"),
                   ("drive_type", "drive"), ("machine_id", "machine"), ("hostname", "host"),
                   ("mac_address", "MAC"), ("access_count", "opened"), ("kind", ""), ("application", "app")):
        if d.get(k) not in (None, "") and not (k == "application" and path == d.get(k)):
            detail.append(f"{lbl} {d[k]}".strip() if lbl else str(d[k]))
    return {"artifact_id": x["artifact_id"], "item_id": x["item_id"], "type": x["type"],
            "source": FA_LABEL.get(x["type"], x["type"]), "kind": d.get("kind"), "ts": x["ts"], "path": path,
            "user": x["user"], "detail": ", ".join(detail), "title": x["title"], "item_name": x["item_name"],
            "ts_basis": d.get("ts_basis"), "evidence_id": x["evidence_id"],
            "local_times": {k: d[k] for k in ("modified_local", "created_local", "accessed_local") if d.get(k)} or None,
            "target_times": {k: d[k] for k in ("target_created", "target_modified", "target_accessed") if d.get(k)}
            or None}


@router.get("/cases/{c}/windows/file-access")
def get_file_access(c: str, request: Request, q: str | None = None, source: str | None = None,
                    evidence_id: int | None = None, sort: str = "-ts", page: int = 1, page_size: int = 200):
    page, page_size = _page(page, page_size)
    types = [t for t in FA_TYPES if not source or FA_LABEL[t].lower() == source.lower() or t == source]
    if not types:
        raise HTTPException(400, f"unknown source: {source}")
    tw, tp = _types_in(types)
    ew, ep = _ev(evidence_id)
    qw, qp = _q(q)
    order = "a.ts IS NULL, a.ts DESC" if sort == "-ts" else "a.ts IS NULL, a.ts"
    with state_of(request).ro(c) as case:
        con = case.db
        where = f"{tw}{ew}{qw}"
        total = con.execute(f"SELECT COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {where}",
                            tp + ep + qp).fetchone()[0]
        rows = con.execute(f"SELECT {ACOLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {where} "
                           f"ORDER BY {order}, a.id LIMIT ? OFFSET ?",
                           tp + ep + qp + [page_size, (page - 1) * page_size]).fetchall()
        aw, ap = _types_in(FA_TYPES)
        facets = [{"value": FA_LABEL[t], "count": n} for t, n in con.execute(
            f"SELECT a.type, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {aw}{ew} GROUP BY 1 "
            "ORDER BY 2 DESC", ap + ep)]
    return {"rows": [_fa_row(_row(r)) for r in rows], "total": total, "page": page, "page_size": page_size,
            "facets": {"source": facets}}


# ======================================================================= curated events
@router.get("/cases/{c}/windows/events")
def get_events(c: str, request: Request, category: str | None = None, event_id: int | None = None,
               q: str | None = None, evidence_id: int | None = None, sort: str = "-ts", page: int = 1,
               page_size: int = 200):
    page, page_size = _page(page, page_size)
    ew, ep = _ev(evidence_id)
    qw, qp = _q(q)
    w, p = "a.type = 'win.event'", []
    if category:
        w += " AND json_extract(a.data, '$.category') = ?"
        p.append(category)
    if event_id is not None:
        w += " AND json_extract(a.data, '$.event_id') = ?"
        p.append(event_id)
    order = "a.ts IS NULL, a.ts DESC" if sort == "-ts" else "a.ts IS NULL, a.ts"
    with state_of(request).ro(c) as case:
        con = case.db
        where = f"{w}{ew}{qw}"
        total = con.execute(f"SELECT COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {where}",
                            p + ep + qp).fetchone()[0]
        rows = con.execute(f"SELECT {ACOLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {where} "
                           f"ORDER BY {order}, a.id LIMIT ? OFFSET ?",
                           p + ep + qp + [page_size, (page - 1) * page_size]).fetchall()
        fac = {}
        for key, expr in (("category", "json_extract(a.data, '$.category')"),
                          ("event_id", "json_extract(a.data, '$.event_id')"),
                          ("channel", "json_extract(a.data, '$.channel')")):
            fac[key] = [{"value": v, "count": n} for v, n in con.execute(
                f"SELECT {expr}, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE a.type = "
                f"'win.event'{ew} GROUP BY 1 ORDER BY 2 DESC LIMIT 60", ep) if v is not None]
    return {"rows": [_row(r) for r in rows], "total": total, "page": page, "page_size": page_size, "facets": fac}


# ======================================================================= all records of one .evtx (on demand)
_CACHE: "collections.OrderedDict[str, list]" = collections.OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 4
EVTX_MAX = 512 * 1024 * 1024


def _evtx_records(case, iid: int) -> tuple[list, dict]:
    row = case.db.execute("SELECT sha256, stored, name, meta, size FROM items WHERE id = ?", (iid,)).fetchone()
    if row is None:
        raise HTTPException(404, f"Item not found: {iid}")
    sha, stored, name, meta, size = row
    m = _d(meta)
    if m.get("windows_artifact") != "evtx":
        raise HTTPException(400, "item is not a parsed Windows event log")
    with _CACHE_LOCK:
        if sha in _CACHE:
            _CACHE.move_to_end(sha)
            return _CACHE[sha], m
    if not (stored and sha and case.cas.has(sha)):
        raise HTTPException(409, "the native of this event log is not stored in the case (index-only evidence); "
                                 "its curated events and indexed text are still available")
    if (size or 0) > EVTX_MAX:
        raise HTTPException(413, "event log too large for the on-demand browser; use search over its indexed text")
    data = case.cas.read(sha, 0, None)
    from analyser.extract.parsers.windows import evtx as _evtx
    recs = []
    for r in _evtx.iter_records(lambda: io.BytesIO(data)):
        r.pop("_rec", None)
        r["ts"] = iso(r["ts"])
        r["level_name"] = _evtx.LEVELS.get(r["level"], str(r["level"]))
        recs.append(r)
    with _CACHE_LOCK:
        _CACHE[sha] = recs
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return recs, m


@router.get("/cases/{c}/windows/evtx/{iid}")
def get_evtx_records(c: str, iid: int, request: Request, event_id: int | None = None, provider: str | None = None,
                     level: str | None = None, q: str | None = None, page: int = 1, page_size: int = 200):
    page, page_size = _page(page, page_size)
    with state_of(request).ro(c) as case:
        recs, meta = _evtx_records(case, iid)
    ql = (q or "").lower()
    sel = [r for r in recs if (event_id is None or r["event_id"] == event_id) and
           (not provider or r["provider"] == provider) and (not level or r["level_name"] == level) and
           (not ql or ql in " ".join(r["strings"]).lower() or ql in r["provider"].lower())]
    fac = {"event_id": collections.Counter(), "provider": collections.Counter(), "level": collections.Counter()}
    for r in recs:
        fac["event_id"][r["event_id"]] += 1
        fac["provider"][r["provider"]] += 1
        fac["level"][r["level_name"]] += 1
    return {"item_id": iid, "channel": meta.get("evtx_channel"), "computer": meta.get("evtx_computer"),
            "total_records": len(recs), "total": len(sel), "page": page, "page_size": page_size,
            "rows": sel[(page - 1) * page_size: page * page_size],
            "facets": {k: [{"value": v, "count": n} for v, n in cnt.most_common(80)] for k, cnt in fac.items()},
            "basis": "parsed on demand from the stored native (read-only); includes records recovered from slack"}


# ======================================================================= finalise: local -> UTC
def _parse_local(s: str):
    try:
        return _dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def on_ingest_finalise(case, actor):
    r = _finalise_network_profiles(case, actor)
    r2 = _finalise_local_fields(case, actor)
    if r is None and r2 is None:
        return None
    return {**(r or {}), **({"local_fields": r2} if r2 else {})}


# os-artifacts: other Windows artifacts that record LOCAL time ('<x>_local' fields listed in data.local_time_fields)
LOCAL_FIELD_TYPES = ("win.setupapi", "win.task", "win.remote_access")


def _finalise_local_fields(case, actor):
    con = case.db
    todo = con.execute("SELECT a.id, a.data, i.evidence_id, a.type FROM artifacts a JOIN items i ON i.id = a.item_id "
                       f"WHERE a.type IN {LOCAL_FIELD_TYPES} AND a.ts IS NULL AND "
                       "json_extract(a.data, '$.local_time_fields') IS NOT NULL AND "
                       "json_extract(a.data, '$.time_conversion') IS NULL").fetchall()
    if not todo:
        return None
    from analyser.extract.parsers.windows._common import local_to_utc
    tzs = _timezones(con)
    n = 0
    for aid, data, ev, _typ in todo:
        tz = tzs.get(ev)
        if not tz:
            continue
        d = _d(data)
        first = None
        for f in d.get("local_time_fields") or []:
            u = local_to_utc(_parse_local(d.get(f)), tz)
            if u is None:
                continue
            key = f[:-6] if f.endswith("_local") else f + "_utc"
            if key == "time":
                key = "time_utc"
            d[key] = iso(u)
            first = u if first is None else first
        if first is None:
            continue
        d["time_conversion"] = (f"DERIVED: local time converted to UTC with the SYSTEM hive time zone of this "
                                f"evidence ({tz.get('key_name') or tz.get('standard_name')}, {tz.get('utc_offset')}, "
                                f"DST rules as recorded)")
        d["ts_basis"] = f"{d['local_time_fields'][0]} (converted from local time)"
        con.execute("UPDATE artifacts SET ts = ?, data = ? WHERE id = ?", (first, json.dumps(d, ensure_ascii=False),
                                                                           aid))
        n += 1
    if n:
        case.audit("windows.local_time_conversion", actor, None,
                   {"artifacts": n, "types": list(LOCAL_FIELD_TYPES), "basis": "SYSTEM hive TimeZoneInformation"})
    return {"converted": n, "pending_without_timezone": len(todo) - n}


def _timezones(con) -> dict:
    tzs: dict = {}
    for ev, data in con.execute("SELECT i.evidence_id, a.data FROM artifacts a JOIN items i ON i.id = a.item_id "
                                "WHERE a.type = 'win.system' AND json_extract(a.data, '$.kind') = 'timezone' "
                                "ORDER BY a.id"):
        tzs.setdefault(ev, _d(data).get("timezone"))
    return tzs


def _finalise_network_profiles(case, actor):
    con = case.db
    todo = con.execute("SELECT a.id, a.data, i.evidence_id FROM artifacts a JOIN items i ON i.id = a.item_id "
                       "WHERE a.type = 'win.network.profile' AND a.ts IS NULL AND "
                       "json_extract(a.data, '$.time_conversion') IS NULL").fetchall()
    if not todo:
        return None
    from analyser.extract.parsers.windows._common import local_to_utc
    tzs = {}
    for ev, data in con.execute("SELECT i.evidence_id, a.data FROM artifacts a JOIN items i ON i.id = a.item_id "
                                "WHERE a.type = 'win.system' AND json_extract(a.data, '$.kind') = 'timezone' "
                                "ORDER BY a.id"):
        tzs.setdefault(ev, _d(data).get("timezone"))
    n = 0
    for aid, data, ev in todo:
        tz = tzs.get(ev)
        if not tz:
            continue
        d = _d(data)
        first = local_to_utc(_parse_local(d.get("first_connected_local")), tz)
        last = local_to_utc(_parse_local(d.get("last_connected_local")), tz)
        if first is None and last is None:
            continue
        d["first_connected"] = iso(first)
        d["last_connected"] = iso(last)
        d["time_conversion"] = (f"DERIVED: local time converted to UTC with the SYSTEM hive time zone of this "
                                f"evidence ({tz.get('key_name') or tz.get('standard_name')}, {tz.get('utc_offset')}, "
                                f"DST rules as recorded)")
        d["ts_basis"] = "last connected (converted from local time)"
        con.execute("UPDATE artifacts SET ts = ?, data = ? WHERE id = ?",
                    (last if last is not None else first, json.dumps(d, ensure_ascii=False), aid))
        n += 1
    if n:
        case.audit("windows.local_time_conversion", actor, None,
                   {"artifacts": n, "type": "win.network.profile", "basis": "SYSTEM hive TimeZoneInformation"})
    return {"converted": n, "pending_without_timezone": len(todo) - n}
