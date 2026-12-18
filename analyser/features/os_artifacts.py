"""OS artifacts (docs/validation/os-artifacts.md): finalise step + coverage endpoint for the macOS / Linux / new
Windows artifact parsers (analyser/extract/parsers/{os_dispatch,macos,linux}, windows new modules).

  GET /api/cases/{c}/os-artifacts/summary   artifact counts per OS-artifact type and evidence, the recorded system
                                            time zones (/etc/timezone), and how many local-time records were / were
                                            not converted (read-only)

Ingest finalise: Linux package logs (apt history.log, dpkg.log) record LOCAL time without a zone. When the same
evidence has /etc/timezone (``os.event`` kind timezone, IANA name), those times are converted to UTC with the IANA
rules (Python zoneinfo / tzdata), labelled DERIVED, and the step is audited. Classic syslog lines (no year) are never
converted automatically.
"""
from __future__ import annotations

import datetime as _dt
import json

from fastapi import APIRouter, Request

from analyser.api.state import state_of

router = APIRouter()

OS_TYPES = ("shell.command", "os.log", "os.logon", "os.event", "persistence.task", "persistence.autostart",
            "remote.ssh", "program.install", "fs.event", "privacy.permission", "user.recent_item",
            "win.shimcache", "win.activity", "win.task", "win.defender", "win.remote_access", "win.wmi",
            "win.powershell_history", "win.setupapi")
CONVERT_TYPES = ("program.install",)


def _d(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _zones(con) -> dict:
    out: dict = {}
    for ev, data in con.execute("SELECT i.evidence_id, a.data FROM artifacts a JOIN items i ON i.id = a.item_id "
                                "WHERE a.type = 'os.event' AND json_extract(a.data, '$.event') = 'timezone' "
                                "AND json_extract(a.data, '$.zone') IS NOT NULL ORDER BY a.id"):
        out.setdefault(ev, _d(data).get("zone"))
    return out


def _utc(local: str, zone) -> float | None:
    try:
        d = _dt.datetime.strptime(local, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    return d.replace(tzinfo=zone).timestamp()


def on_ingest_finalise(case, actor):
    con = case.db
    todo = con.execute("SELECT a.id, a.data, i.evidence_id FROM artifacts a JOIN items i ON i.id = a.item_id "
                       f"WHERE a.type IN ({','.join('?' * len(CONVERT_TYPES))}) AND a.ts IS NULL AND "
                       "json_extract(a.data, '$.time_local') IS NOT NULL AND "
                       "json_extract(a.data, '$.time_conversion') IS NULL", CONVERT_TYPES).fetchall()
    if not todo:
        return None
    zones = _zones(con)
    if not zones:
        return {"converted": 0, "pending_without_timezone": len(todo)}
    from zoneinfo import ZoneInfo
    cache: dict = {}
    n = 0
    for aid, data, ev in todo:
        name = zones.get(ev)
        if not name:
            continue
        try:
            zone = cache.setdefault(name, ZoneInfo(name))
        except Exception:  # noqa: BLE001 - unknown zone name: leave the record as recorded
            continue
        d = _d(data)
        u = _utc(d.get("time_local"), zone)
        if u is None:
            continue
        d["time_utc"] = _dt.datetime.fromtimestamp(u, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if d.get("end_local"):
            e = _utc(d["end_local"], zone)
            if e is not None:
                d["end_utc"] = _dt.datetime.fromtimestamp(e, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        d["time_conversion"] = (f"DERIVED: local time converted to UTC with the evidence's /etc/timezone "
                                f"({name}, IANA rules)")
        d["ts_basis"] = "time_local (converted from local time)"
        con.execute("UPDATE artifacts SET ts = ?, data = ? WHERE id = ?", (u, json.dumps(d, ensure_ascii=False), aid))
        n += 1
    if n:
        case.audit("os_artifacts.local_time_conversion", actor, None,
                   {"artifacts": n, "types": list(CONVERT_TYPES), "basis": "/etc/timezone (IANA)"})
    return {"converted": n, "pending_without_timezone": len(todo) - n}


@router.get("/cases/{c}/os-artifacts/summary")
def get_summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        rows = con.execute(f"SELECT i.evidence_id, a.type, COUNT(*), SUM(a.ts IS NULL) FROM artifacts a "
                           f"JOIN items i ON i.id = a.item_id WHERE a.type IN ({','.join('?' * len(OS_TYPES))}) "
                           "GROUP BY 1, 2 ORDER BY 1, 2", OS_TYPES).fetchall()
        zones = _zones(con)
    out: dict = {}
    for ev, typ, n, no_ts in rows:
        e = out.setdefault(ev, {"evidence_id": ev, "types": {}, "timezone": zones.get(ev)})
        e["types"][typ] = {"count": n, "without_time": no_ts}
    return {"evidences": list(out.values()),
            "note": "Counts of OS artifacts per evidence. 'without_time' = records whose format stores no time or "
                    "only local time without a known zone (see docs/validation/os-artifacts.md)."}
