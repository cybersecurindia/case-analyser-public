"""Per-evidence time zones for device-local timestamps (court use: correct times, basis stated).

  GET  /api/timezones/zones                         IANA zone names + Windows names (CLDR mapping) for pickers
  GET  /api/cases/{c}/timezone                      case display time zone (case_info 'timezone', default UTC)
  PUT  /api/cases/{c}/timezone                      {tz_name} - display / report zone only (no data changes)
  GET  /api/cases/{c}/timezones                     every evidence: setting + counts of local-time records
  GET  /api/cases/{c}/evidence/{id}/timezone        setting, suggestions (registry / EXIF offsets / phone settings),
                                                    counts by time basis, last recompute job
  PUT  /api/cases/{c}/evidence/{id}/timezone        {tz_name | null, source?: examiner|registry|detected}
                                                    -> {job_id}; job 'timezone' recomputes derived UTC times of
                                                    local-time records (basis local_*, zone not stated in the record)
                                                    without re-ingest; audited with before/after counts. ?wait=1 runs
                                                    it inside the request.

Data model and conversion rules: analyser/core/timezones.py. Original item data is never modified: only the
derived UTC epoch (artifacts.ts, comms.ts, items.doc_time) and the derived time-basis keys change; the raw source
value (ts_raw / doc_time_raw) and the wall-clock reading (ts_local / doc_time_local) stay as recorded.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from collections import Counter

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.core import timezones as tzs

router = APIRouter()

_LOCAL_IN = "('local_unknown','local_assumed','local_detected')"
_ART_SEL = ("FROM artifacts a JOIN items i ON i.id = a.item_id WHERE i.evidence_id = ? AND json_valid(a.data) AND "
            f"json_extract(a.data, '$.time_basis') IN {_LOCAL_IN} AND "
            "COALESCE(json_extract(a.data, '$.time_zone_source'), 'evidence') = 'evidence'")
_ITEM_SEL = ("FROM items WHERE evidence_id = ? AND meta IS NOT NULL AND json_valid(meta) AND "
             f"json_extract(meta, '$.time_basis') IN {_LOCAL_IN} AND "
             "COALESCE(json_extract(meta, '$.time_zone_source'), 'evidence') = 'evidence'")
PHONE_SETTING_FILES = ("settings_global.xml", "settings_system.xml", "settings_secure.xml", "build.prop",
                       "persist.sys.timezone", "default.prop", "com.apple.preferences.datetime.plist",
                       "com.apple.timezone.plist", "com.apple.AppSupport.plist")
_PHONE_TZ_RES = (re.compile(r"persist\.sys\.timezone\s*[=:\]]?\s*\[?\s*([A-Za-z]+/[A-Za-z0-9_+\-/]+)"),
                 re.compile(r"name=\"?time_zone\"?\s+value=\"([A-Za-z]+/[A-Za-z0-9_+\-/]+)\""),
                 re.compile(r"(?:TimeZoneName|timezone|TimeZone)\W{1,6}([A-Z][A-Za-z]+/[A-Za-z0-9_+\-/]+)"))


def _jd(s, default=None):
    try:
        v = json.loads(s) if isinstance(s, str) else s
        return v if v is not None else default
    except (TypeError, ValueError):
        return default


# ================================================================================================ core logic
def get_setting(con, evidence_id: int) -> dict | None:
    r = con.execute("SELECT evidence_id, tz_name, source, set_by, set_at, detail FROM evidence_tz WHERE evidence_id=?",
                    (int(evidence_id),)).fetchone()
    if not r:
        return None
    return {"evidence_id": r[0], "tz_name": r[1], "source": r[2], "set_by": r[3], "set_at": r[4],
            "detail": _jd(r[5], None), "basis": tzs.basis_for_source(r[2])}


def counts(con, evidence_id: int) -> dict:
    """Records with a stated time basis in this evidence, by basis (artifacts and items)."""
    out = {"artifacts": {}, "items": {}}
    for b, n in con.execute(
            "SELECT json_extract(a.data, '$.time_basis') b, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id "
            "WHERE i.evidence_id = ? AND json_valid(a.data) AND json_extract(a.data, '$.time_basis') IN "
            f"('utc',{_LOCAL_IN[1:]} GROUP BY b", (int(evidence_id),)):
        out["artifacts"][b] = n
    for b, n in con.execute(
            "SELECT json_extract(meta, '$.time_basis') b, COUNT(*) FROM items WHERE evidence_id = ? AND meta IS NOT NULL "
            f"AND json_valid(meta) AND json_extract(meta, '$.time_basis') IN ('utc',{_LOCAL_IN[1:]} GROUP BY b",
            (int(evidence_id),)):
        out["items"][b] = n
    out["adjustable"] = (con.execute(f"SELECT COUNT(*) {_ART_SEL}", (int(evidence_id),)).fetchone()[0]
                         + con.execute(f"SELECT COUNT(*) {_ITEM_SEL}", (int(evidence_id),)).fetchone()[0])
    return out


def _apply_keys(d: dict, prefix_local: str, tz_name: str | None, basis: str, note: str | None) -> None:
    d["time_basis"] = basis
    if tz_name:
        d["time_zone"] = tz_name
        d["time_zone_source"] = "evidence"
    else:
        d.pop("time_zone", None)
        d.pop("time_zone_source", None)
    if note:
        d["time_note"] = note
    else:
        d.pop("time_note", None)


def recompute(con, evidence_id: int, tz_name: str | None, source: str | None = "examiner",
              progress=None) -> dict:
    """Re-derive UTC times of local-time records in one evidence with ``tz_name`` (None = zone unknown).
    Idempotent: a second run with the same zone changes nothing. Caller commits."""
    ev = int(evidence_id)
    basis = tzs.basis_for_source(source) if tz_name else tzs.LOCAL_UNKNOWN
    if tz_name and tzs.zone(tz_name) is None:
        raise ValueError(f"Time zone not available: {tz_name}")
    st = Counter()
    notes = Counter()
    rows = con.execute(f"SELECT a.id, a.ts, a.data {_ART_SEL}", (ev,)).fetchall()
    total = len(rows)
    for n, (aid, old_ts, data) in enumerate(rows, 1):
        d = _jd(data, {})
        local = tzs.parse_local(d.get("ts_local"))
        if local is None:
            st["artifacts_without_local_reading"] += 1
            continue
        new_ts, note = tzs.local_to_epoch(local, tz_name)
        if new_ts is None:
            st["artifacts_not_converted"] += 1
            continue
        before = json.dumps(d, sort_keys=True)
        if d.get("ts") == old_ts:
            d["ts"] = new_ts
        if "taken" in d and d.get("taken") == old_ts:
            d["taken"] = new_ts
        _apply_keys(d, "ts_local", tz_name, basis, note)
        if note:
            notes["dst"] += 1
        if new_ts == old_ts and json.dumps(d, sort_keys=True) == before:
            st["artifacts_unchanged"] += 1
            continue
        con.execute("UPDATE artifacts SET ts = ?, data = ? WHERE id = ?",
                    (new_ts, json.dumps(d, ensure_ascii=False), aid))
        if new_ts != old_ts:
            st["comms_changed"] += con.execute("UPDATE comms SET ts = ? WHERE artifact_id = ?", (new_ts, aid)).rowcount
        st["artifacts_changed"] += 1
        if progress and n % 2000 == 0:
            progress(n, total)
    for iid, old, meta in con.execute(f"SELECT id, doc_time, meta {_ITEM_SEL}", (ev,)).fetchall():
        m = _jd(meta, {})
        before = json.dumps(m, sort_keys=True)
        new, note = old, None
        local = tzs.parse_local(m.get("doc_time_local"))
        if local is not None:
            new, note = tzs.local_to_epoch(local, tz_name)
            if new is None:
                st["items_not_converted"] += 1
                continue
        elif m.get("doc_time_from") == "first_message":
            r = con.execute("SELECT MIN(ts), MAX(ts) FROM artifacts WHERE item_id = ? AND ts IS NOT NULL AND "
                            f"json_valid(data) AND json_extract(data, '$.time_basis') IN {_LOCAL_IN}", (iid,)).fetchone()
            if r and r[0] is not None:
                new = r[0]
                m["first_message"] = tzs_iso(r[0])
                m["last_message"] = tzs_iso(r[1])
        _apply_keys(m, "doc_time_local", tz_name, basis, note)
        if m.get("timezone") == "device local time (stored as UTC)" or str(m.get("timezone", "")).startswith(
                "device local time"):
            m["timezone"] = (f"device local time, converted with {tz_name} ({tzs.short_label(basis, tz_name)})"
                             if tz_name else "device local time (stored as UTC)")
        if new == old and json.dumps(m, sort_keys=True) == before:
            st["items_unchanged"] += 1
            continue
        con.execute("UPDATE items SET doc_time = ?, meta = ? WHERE id = ?",
                    (new, json.dumps(m, ensure_ascii=False), iid))
        st["items_changed"] += 1
    out = {k: st.get(k, 0) for k in ("artifacts_changed", "artifacts_unchanged", "items_changed", "items_unchanged",
                                      "comms_changed")}
    out.update({k: v for k, v in st.items() if k not in out})
    out["dst_notes"] = notes.get("dst", 0)
    out["basis"] = basis
    out["tz_name"] = tz_name
    return out


def tzs_iso(t):
    from analyser.extract.textutil import iso
    return iso(t)


# ------------------------------------------------------------------------------------------- suggestions
def suggestions(con, evidence_id: int) -> list[dict]:
    """Candidate zones for an evidence, strongest first: Windows registry, phone settings, EXIF offsets."""
    ev = int(evidence_id)
    out: list[dict] = []
    seen = set()

    def add(s):
        key = (s["tz_name"], s["source"])
        if s["tz_name"] and key not in seen:
            seen.add(key)
            out.append(s)

    # 1. Windows SYSTEM hive TimeZoneInformation (parsers/windows -> artifacts win.system kind=timezone)
    try:
        rows = con.execute(
            "SELECT a.id, a.data, i.vpath FROM artifacts a JOIN items i ON i.id = a.item_id WHERE i.evidence_id = ? "
            "AND a.type = 'win.system' AND json_valid(a.data) AND json_extract(a.data, '$.kind') = 'timezone' "
            "ORDER BY a.id", (ev,)).fetchall()
    except sqlite3.Error:
        rows = []
    for aid, data, vpath in rows:
        tz = (_jd(data, {}) or {}).get("timezone") or {}
        wname = tz.get("key_name") or tz.get("standard_name")
        iana = tzs.windows_to_iana(wname) or (tzs.normalise_zone(tz.get("iana_guess")) if tz.get("iana_guess") else None)
        if not iana and tz.get("bias_minutes") is not None and not tz.get("daylight_start"):
            iana = tzs.normalise_zone(tzs.fixed_offset_label(-int(tz["bias_minutes"])))
        if iana:
            add({"tz_name": iana, "source": "registry", "confidence": "high",
                 "reason": f"Windows registry TimeZoneInformation: \u201c{wname}\u201d ({tz.get('utc_offset')} standard)"
                           f" mapped with {tzs.mapping_source()}",
                 "detail": {"artifact_id": aid, "vpath": vpath, "windows_name": wname, "utc_offset": tz.get("utc_offset")}})
    # 2. phone settings files (Android persist.sys.timezone / settings_global time_zone, iOS preferences)
    try:
        q = ",".join("?" * len(PHONE_SETTING_FILES))
        prow = con.execute(
            f"SELECT i.id, i.vpath, f.content FROM items i JOIN fts_items f ON f.rowid = i.id WHERE i.evidence_id = ? "
            f"AND lower(i.name) IN ({q}) LIMIT 50", (ev, *[x.lower() for x in PHONE_SETTING_FILES])).fetchall()
    except sqlite3.Error:
        prow = []
    for iid, vpath, content in prow:
        for rx in _PHONE_TZ_RES:
            mm = rx.search(content or "")
            if mm:
                z = tzs.normalise_zone(mm.group(1))
                if z:
                    add({"tz_name": z, "source": "detected", "confidence": "high",
                         "reason": f"Phone settings: time zone \u201c{mm.group(1)}\u201d in {vpath.rsplit('/', 1)[-1]}",
                         "detail": {"item_id": iid, "vpath": vpath}})
                break
    # 3. EXIF OffsetTime majority (pictures that state their own offset)
    samples = []
    for dt, zn in con.execute(
            "SELECT doc_time, json_extract(meta, '$.time_zone') FROM items WHERE evidence_id = ? AND meta IS NOT NULL "
            "AND json_valid(meta) AND json_extract(meta, '$.time_basis') = 'local_detected' AND "
            "json_extract(meta, '$.time_zone_source') = 'record' AND doc_time IS NOT NULL LIMIT 5000", (ev,)):
        off = 0 if zn == "UTC" else tzs.parse_offset(zn)
        if off is not None:
            samples.append((dt, off))
    if samples:
        cnt = Counter(o for _, o in samples)
        top, k = cnt.most_common(1)[0]
        share = k / len(samples)
        # zones consistent with every offset seen (DST pairs such as +00:00/+01:00 narrow it to e.g. Europe/London)
        sub = samples[:: max(1, len(samples) // 300)]
        cands = tzs.zones_for_offsets(sub)
        detail = {"pictures": len(samples), "offsets": {tzs.fixed_offset_label(o): n for o, n in cnt.most_common(6)},
                  "candidates": cands}
        reason = (f"EXIF OffsetTime in {len(samples)} picture(s): {tzs.fixed_offset_label(top)} in {share:.0%}"
                  + (f"; zones consistent with all offsets: {', '.join(cands[:4])}" if cands else ""))
        conf = "medium" if share >= 0.8 and len(samples) >= 3 else "low"
        # one offset only cannot tell zones apart (Asia/Kolkata vs Asia/Colombo): suggest exactly what is evidenced
        fixed = "UTC" if top == 0 else tzs.fixed_offset_label(top)
        add({"tz_name": cands[0] if cands and len(cnt) > 1 else fixed,
             "source": "detected", "confidence": conf, "reason": reason, "detail": detail})
    return out


def set_setting(case, evidence_id: int, tz_name: str | None, source: str, actor: str | None,
                detail: dict | None = None) -> tuple[dict | None, dict | None]:
    """Store (or clear) the evidence time zone; returns (before, after). Audited. Caller commits."""
    con = case.db
    before = get_setting(con, evidence_id)
    if tz_name:
        con.execute("INSERT OR REPLACE INTO evidence_tz(evidence_id, tz_name, source, set_by, set_at, detail) "
                    "VALUES (?,?,?,?,?,?)", (int(evidence_id), tz_name, source, actor, time.time(),
                                             json.dumps(detail) if detail else None))
    else:
        con.execute("DELETE FROM evidence_tz WHERE evidence_id = ?", (int(evidence_id),))
    after = get_setting(con, evidence_id)
    case.audit("evidence.timezone.set", actor, f"evidence:{int(evidence_id)}",
               {"before": _brief(before), "after": _brief(after)})
    return before, after


def _brief(s):
    return {"tz_name": s["tz_name"], "source": s["source"]} if s else None


def apply(case, evidence_id: int, actor: str | None, progress=None) -> dict:
    """Recompute one evidence with its stored setting; audited with before/after counts. Caller commits."""
    con = case.db
    s = get_setting(con, evidence_id)
    before = counts(con, evidence_id)
    res = recompute(con, evidence_id, s["tz_name"] if s else None, s["source"] if s else None, progress)
    after = counts(con, evidence_id)
    res["counts_before"], res["counts_after"] = before, after
    case.audit("timezone.recompute", actor, f"evidence:{int(evidence_id)}",
               {"tz_name": res["tz_name"], "basis": res["basis"], "artifacts_changed": res["artifacts_changed"],
                "items_changed": res["items_changed"], "comms_changed": res["comms_changed"],
                "dst_notes": res["dst_notes"], "counts_before": before, "counts_after": after,
                "derived": "UTC epoch of local-time records only; raw source values unchanged"})
    return res


AUTO_APPLY_REGISTRY_TZ = False


def on_ingest_finalise(case, actor):
    """New records of evidence with a zone get it applied; evidence without one gets the Windows registry zone
    when every SYSTEM hive in it agrees (source 'registry')."""
    con = case.db
    out = {}
    for (ev,) in con.execute("SELECT id FROM evidence ORDER BY id").fetchall():
        s = get_setting(con, ev)
        # Policy: a detected zone (e.g. Windows registry) is only SUGGESTED (GET .../timezone -> suggestions);
        # the examiner confirms it, so a person takes responsibility for the setting. Set AUTO_APPLY_REGISTRY_TZ
        # to True only if the lab's SOP allows automatic application.
        if s is None and AUTO_APPLY_REGISTRY_TZ:
            reg = [x for x in suggestions(con, ev) if x["source"] == "registry"]
            if reg and len({x["tz_name"] for x in reg}) == 1:
                set_setting(case, ev, reg[0]["tz_name"], "registry", actor or "system",
                            {"auto": True, "reason": reg[0]["reason"], **reg[0]["detail"]})
                s = get_setting(con, ev)
        if s is None:
            continue
        if con.execute(f"SELECT 1 {_ART_SEL} AND COALESCE(json_extract(a.data, '$.time_zone'), '') != ? LIMIT 1",
                       (ev, s["tz_name"])).fetchone() is None and \
                con.execute(f"SELECT 1 {_ITEM_SEL} AND COALESCE(json_extract(meta, '$.time_zone'), '') != ? LIMIT 1",
                            (ev, s["tz_name"])).fetchone() is None:
            continue
        r = apply(case, ev, actor)
        out[str(ev)] = {k: r[k] for k in ("tz_name", "artifacts_changed", "items_changed")}
    return out or None


# ================================================================================================ API
def _state(request):
    from analyser.api.state import actor_of, state_of
    return state_of(request), actor_of(request)


def _evidence(case, evidence_id: int):
    r = case.db.execute("SELECT id, label FROM evidence WHERE id = ?", (int(evidence_id),)).fetchone()
    if not r:
        raise HTTPException(404, f"Evidence not found: {evidence_id}")
    return r


@router.get("/timezones/zones")
def list_zones():
    try:
        from zoneinfo import available_timezones
        names = sorted(n for n in available_timezones()
                       if "/" in n and not n.startswith(("Etc/", "SystemV/", "posix/", "right/")))
    except Exception:  # noqa: BLE001
        names = []
    from analyser.core.windows_zones import WINDOWS_TO_IANA
    return {"zones": ["UTC"] + names, "windows": {k: tzs.windows_to_iana(k) for k in sorted(WINDOWS_TO_IANA)},
            "database": tzs.tz_database(), "windows_mapping": tzs.mapping_source(),
            "bases": {b: tzs.BASIS_TEXT[b] for b in tzs.BASES}}


@router.get("/cases/{c}/timezone")
def get_case_tz(c: str, request: Request):
    st, _ = _state(request)
    with st.ro(c) as case:
        r = case.db.execute("SELECT value FROM case_info WHERE key='timezone'").fetchone()
    return {"tz_name": (r[0] if r and r[0] else "UTC")}


@router.put("/cases/{c}/timezone")
def put_case_tz(c: str, request: Request, body: dict = Body(default={})):
    st, actor = _state(request)
    z = tzs.normalise_zone(body.get("tz_name") or "UTC")
    if not z:
        raise HTTPException(400, f"Unknown time zone: {body.get('tz_name')}")
    with st.rw(c) as case:
        old = case.info().get("timezone") or "UTC"
        case.set_info("timezone", z)
        case.audit("case.timezone.set", actor, None, {"before": old, "after": z, "scope": "display and reports only"})
    return {"tz_name": z}


@router.get("/cases/{c}/timezones")
def list_evidence_tz(c: str, request: Request):
    st, _ = _state(request)
    with st.ro(c) as case:
        out = []
        for ev, label in case.db.execute("SELECT id, label FROM evidence ORDER BY id").fetchall():
            cnt = counts(case.db, ev)
            out.append({"evidence_id": ev, "label": label, "setting": get_setting(case.db, ev),
                        "local_unknown": cnt["artifacts"].get("local_unknown", 0) + cnt["items"].get("local_unknown", 0),
                        "counts": cnt})
    return {"evidence": out}


@router.get("/cases/{c}/evidence/{evidence_id}/timezone")
def get_evidence_tz(c: str, evidence_id: int, request: Request):
    st, _ = _state(request)
    with st.ro(c) as case:
        ev = _evidence(case, evidence_id)
        job = case.db.execute("SELECT id, status, message, result FROM jobs WHERE kind = 'timezone' AND "
                              "json_extract(params, '$.evidence_id') = ? ORDER BY id DESC LIMIT 1",
                              (int(evidence_id),)).fetchone()
        return {"evidence_id": ev[0], "label": ev[1], "setting": get_setting(case.db, evidence_id),
                "suggestions": suggestions(case.db, evidence_id), "counts": counts(case.db, evidence_id),
                "database": tzs.tz_database(), "windows_mapping": tzs.mapping_source(),
                "last_job": ({"id": job[0], "status": job[1], "message": job[2], "result": _jd(job[3], None)}
                             if job else None)}


def run_job(case_path: str, job_id: int, evidence_id: int, actor: str | None):
    from analyser.api import jobs as case_jobs
    from analyser.core.case import Case
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "recompute")
        res = apply(case, evidence_id, actor,
                    progress=lambda d, t: case.job_update(job_id, commit=False, done=d, total=t))
        case.db.commit()
        msg = (f"{res['artifacts_changed']} record(s) and {res['items_changed']} item(s) recomputed with "
               f"{res['tz_name'] or 'no time zone (local, zone unknown)'}")
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(), message=msg)
        return res
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except sqlite3.Error:
            pass
        case_jobs._fail(case_path, job_id, exc)
        raise
    finally:
        case.close()


@router.put("/cases/{c}/evidence/{evidence_id}/timezone")
def put_evidence_tz(c: str, evidence_id: int, request: Request, body: dict = Body(default={}), wait: bool = False):
    st, actor = _state(request)
    raw = body.get("tz_name")
    source = str(body.get("source") or "examiner")
    if source not in tzs.SOURCES:
        raise HTTPException(400, f"source must be one of {', '.join(tzs.SOURCES)}")
    z = None
    if raw not in (None, ""):
        z = tzs.normalise_zone(raw)
        if not z or tzs.zone(z) is None:
            raise HTTPException(400, f"Unknown time zone: {raw}")
    with st.rw(c) as case:
        _evidence(case, evidence_id)
        busy = case.db.execute("SELECT id FROM jobs WHERE kind = 'timezone' AND status IN ('queued','running') AND "
                               "json_extract(params, '$.evidence_id') = ?", (int(evidence_id),)).fetchone()
        if busy:
            raise HTTPException(409, f"A time-zone recompute is already running for this evidence (job {busy[0]})")
        detail = body.get("detail") if isinstance(body.get("detail"), dict) else None
        before, after = set_setting(case, evidence_id, z, source, actor, detail)
        case.db.commit()
        job_id = case.job_create("timezone", {"evidence_id": int(evidence_id), "tz_name": z, "source": source,
                                              "actor": actor})
        path = case.path
    if wait:
        try:
            res = run_job(path, job_id, int(evidence_id), actor)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(500, f"Recompute failed: {type(e).__name__}: {e}")
        return {"job_id": job_id, "setting": after, "before": before, "result": res}
    st.start_job_thread(path, job_id, _quiet_job, path, job_id, int(evidence_id), actor)
    return {"job_id": job_id, "setting": after, "before": before}


def _quiet_job(*a):
    try:
        run_job(*a)
    except BaseException:  # noqa: BLE001 - recorded on the job row by run_job
        pass
