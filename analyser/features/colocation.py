"""Co-location analysis (docs/validation/persons.md §Co-location): when were two persons / devices near each other,
and who was near a place at a time.

Location evidence used (all existing parsed records; nothing is written):
  gps    coordinates with a time: ``media.gps`` (picture EXIF, video atoms, phone location databases, Google
         Photos sidecars), Google Takeout ``location.visit / trip / point``, map links shared in chats (attributed to
         the SENDER), and any other record type whose data carries lat / lon with a time (``location.*``, ``cell.*``,
         ``cdr.*``, ``telecom.*``, ``tower.*`` - e.g. call-detail records with a tower position; a record carrying a
         party number is attributed to that number)
  wifi   the same access point (BSSID) recorded by both subjects within the time window (known-network records:
         last-joined / last-associated times)
  cell   the same cell identity (MCC-MNC-LAC/TAC-CI or CGI) recorded by both within the time window, where the
         records hold cell identities (absent from most extractions; reported as "no cell records")

Attribution - whose location a fix is:
  device         the location record belongs to the subject's device (evidence linked to the person as a device,
                 directly or through the custodian)
  picture        a picture / video on the subject's device: shows where the CAMERA was; the picture may have been
                 received from someone else
  shared_by      a map link the subject sent in a chat: the sender chose to share the position - not necessarily
                 where they were
  party          a telecom record that names the subject's number

Matching: a pair of fixes (one per subject) is a co-location when the great-circle distance <= D metres and the
times differ by <= T minutes; consecutive pairs no more than T apart form one MEETING. Pairs where both fixes come from
the same file (same SHA-256: a forwarded picture) or the same record are EXCLUDED and counted. Times recorded without a
time zone (camera clocks) are flagged ``time_uncertain``. Accuracy radii are reported; with
``use_accuracy=true`` the test is distance <= D + accuracy_a + accuracy_b.

  GET  /api/cases/{c}/colocation/subjects                  -> persons, devices, custodians to pick from
  GET  /api/cases/{c}/colocation?a=&b=&distance_m=&window_min=&date_from=&date_to=&kinds=gps,wifi,cell&use_accuracy=
       a / b: person:<id> | evidence:<id> | custodian:<name> | ident:<kind>:<value>
       -> {params, a, b, fixes: {a, b}, meetings, excluded, notes}
  GET  /api/cases/{c}/colocation/near?lat=&lon=&radius_m=&date_from=&date_to=
       -> {params, subjects: [{subject, fixes, closest_m, first, last, evidence}], fixes}
  POST /api/cases/{c}/colocation/export   {<the same parameters>, format: docx|pdf|xlsx, mode: pair|near}
       -> {file, sha256, bytes}; audit ``colocation.export`` with the parameters and the file SHA-256

Investigative aid: a co-location shows that two location RECORDS were close in place and time; it does not by itself
show that the persons met. Every meeting lists the records it rests on.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import os
import re
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks, time_param
from analyser.core.case import TOOL_NAME, TOOL_VERSION

from . import locations as L
from . import persons_graph as G

router = APIRouter()

VERSION = 1
MAX_FIXES = 300_000
MAX_PAIRS = 100_000
MAX_MEETINGS = 5000
GENERIC_PREFIX = ("location.", "cell.", "cdr.", "telecom.", "tower.")
LAT_KEYS = ("lat", "latitude", "tower_lat", "site_lat")
LON_KEYS = ("lon", "lng", "longitude", "tower_lon", "site_lon", "site_lng")
PARTY_KEYS = ("msisdn", "a_party", "b_party", "phone", "number", "calling_number", "called_number", "party")
ACC_KEYS = ("accuracy_m", "accuracy", "horizontal_accuracy", "radius_m")
ATTR_LABEL = {"device": "location record of the device", "picture": "picture / video on the device (camera position)",
              "shared_by": "map link sent in a chat", "party": "telecom record naming the number"}
NOTE = ("Investigative aid: a co-location means two location records were within the distance and time window; it "
        "does not by itself show that the persons met. Picture positions show where the camera was (the picture may "
        "have been received); a map link shows a place the sender chose to share. Check each record.")


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def haversine_m(a_lat, a_lon, b_lat, b_lon) -> float:
    return L.haversine_km(a_lat, a_lon, b_lat, b_lon) * 1000.0


# ============================================================================ subjects
def subject(con, spec: str) -> dict:
    """person:<id> | evidence:<id> | custodian:<name> | ident:<kind>:<value> -> {spec, label, devices, keys, names,
    person_id?}."""
    spec = (spec or "").strip()
    kind, _, rest = spec.partition(":")
    if kind == "person":
        from .persons import person_context, person_row
        try:
            pid = int(rest)
        except ValueError:
            _bad(f"Invalid subject: {spec}")
        p = person_row(con, pid)
        if not p:
            _bad(f"Person not found: {pid}", 404)
        ctx = person_context(con, pid)
        return {"spec": spec, "label": f"#{pid} {p['name']}", "devices": ctx["devices"], "keys": set(ctx["keys"]),
                "names": {n.casefold() for n in ctx["names"]}, "person_id": pid}
    if kind == "evidence":
        r = con.execute("SELECT e.id, e.label, c.name FROM evidence e LEFT JOIN custodians c ON c.id = e.custodian_id "
                        "WHERE e.id=?", (int(rest) if rest.isdigit() else -1,)).fetchone()
        if not r:
            _bad(f"Evidence not found: {rest}", 404)
        return {"spec": spec, "label": f"{r[1]}" + (f" ({r[2]})" if r[2] else ""), "devices": [r[0]], "keys": set(),
                "names": set()}
    if kind == "custodian":
        devs = [x[0] for x in con.execute("SELECT e.id FROM evidence e JOIN custodians c ON c.id = e.custodian_id "
                                          "WHERE c.name = ?", (rest,))]
        if not devs:
            _bad(f"No evidence for custodian: {rest}", 404)
        return {"spec": spec, "label": rest, "devices": devs, "keys": set(), "names": set()}
    if kind == "ident":
        k2, _, v2 = rest.partition(":")
        r = G.norm_value(k2, v2)
        if not r:
            _bad(f"Invalid identifier: {rest}")
        return {"spec": spec, "label": f"{G.KIND_LABEL.get(k2, k2)} {r[1]}", "devices": [],
                "keys": set(G.comm_keys(k2, r[0])), "names": set()}
    _bad(f"Invalid subject: {spec} (use person:<id>, evidence:<id>, custodian:<name> or ident:<kind>:<value>)")


def subjects(con) -> dict:
    persons = [{"spec": f"person:{r[0]}", "label": r[1]} for r in con.execute(
        "SELECT id, name FROM persons WHERE status='active' ORDER BY name COLLATE NOCASE")]
    devices = [{"spec": f"evidence:{r[0]}", "label": r[1] + (f" ({r[2]})" if r[2] else "")} for r in con.execute(
        "SELECT e.id, e.label, c.name FROM evidence e LEFT JOIN custodians c ON c.id = e.custodian_id ORDER BY e.id")]
    custodians = [{"spec": f"custodian:{r[0]}", "label": r[0]} for r in con.execute(
        "SELECT DISTINCT c.name FROM custodians c JOIN evidence e ON e.custodian_id = c.id ORDER BY c.name")]
    return {"persons": persons, "devices": devices, "custodians": custodians}


# ============================================================================ fixes
def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _first(d: dict, keys):
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _uncertain(tb: str | None) -> bool:
    t = (tb or "").lower()
    return any(x in t for x in ("no time zone", "camera clock", "local_unknown", "some devices write local"))


def _cell_key(d: dict) -> str | None:
    cgi = d.get("cgi") or d.get("ecgi")
    if cgi:
        return "cgi:" + re.sub(r"[^0-9A-Za-z]", "", str(cgi)).lower()
    mcc, mnc = d.get("mcc"), d.get("mnc")
    lac = d.get("lac") if d.get("lac") not in (None, "") else d.get("tac")
    ci = _first(d, ("ci", "cid", "cell_id", "cellid", "eci"))
    if None in (mcc, mnc, lac, ci) or "" in (mcc, mnc, lac, ci):
        return None
    return f"cell:{mcc}-{mnc}-{lac}-{ci}"


def _party_match(d: dict, keys: set) -> bool:
    if not keys:
        return False
    for k in PARTY_KEYS:
        v = d.get(k)
        if v in (None, ""):
            continue
        p = G.norm_phone(v)
        if p and p in keys:
            return True
    return False


def fixes(con, subj: dict, date_from: float | None = None, date_to: float | None = None,
          kinds: tuple = ("gps", "wifi", "cell")) -> list[dict]:
    """Location fixes attributable to a subject (see module doc), sorted by time; fixes without a time are skipped."""
    devs = set(subj["devices"])
    keys = subj["keys"]
    names = subj["names"]
    out: list[dict] = []
    if "gps" in kinds:
        recs = []
        for ev in sorted(devs):
            recs += L.collect(con, date_from=date_from, date_to=date_to, evidence_id=ev,
                              sources=["exif", "video", "other", "takeout"])
        for r in recs:
            if r["_ts"] is None:
                continue
            attr = "picture" if r["source"] in ("exif", "video") else "device"
            out.append(_fix_from_loc(r, attr))
        if keys or names or devs:
            for r in L.collect(con, date_from=date_from, date_to=date_to, sources=["chat"]):
                if r["_ts"] is None:
                    continue
                snd = str(r.get("sender") or "")
                mine = (snd == "(device owner)" and r.get("evidence_id") in devs) or snd.casefold() in names
                if not mine and keys:
                    c = G.classify(snd)
                    mine = bool(c) and any(k in keys for k in G.comm_keys(c[0], c[1]))
                if mine:
                    out.append(_fix_from_loc(r, "shared_by"))
        out += _generic(con, devs, keys, date_from, date_to)
    if "wifi" in kinds or "cell" in kinds:
        out += _network(con, devs, date_from, date_to, kinds)
    out = [f for f in out if f["t"] is not None and (date_from is None or f["t"] >= date_from)
           and (date_to is None or f["t"] <= date_to)]
    out.sort(key=lambda f: (f["t"], f["artifact_id"], f.get("span") or 0))
    if len(out) > MAX_FIXES:
        out = out[:MAX_FIXES]
    _hashes(con, out)
    return out


def _fix_from_loc(r: dict, attr: str) -> dict:
    return {"kind": "gps", "t": r["_ts"], "lat": r["lat"], "lon": r["lon"], "acc": _num(r.get("accuracy_m")),
            "artifact_id": r["artifact_id"], "item_id": r["item_id"], "evidence_id": r.get("evidence_id"),
            "vpath": r.get("vpath"), "source": r["source"], "basis": r["basis"], "attribution": attr,
            "time_basis": r.get("time_basis"), "time_uncertain": _uncertain(r.get("time_basis")),
            "span": (r.get("text_span") or [0])[0], "sender": r.get("sender")}


def _generic(con, devs: set, keys: set, date_from, date_to) -> list[dict]:
    out = []
    like = " OR ".join("a.type LIKE ?" for _ in GENERIC_PREFIX)
    w, p = [f"({like})", "a.ts IS NOT NULL"], [x + "%" for x in GENERIC_PREFIX]
    if date_from is not None:
        w.append("a.ts >= ?")
        p.append(date_from)
    if date_to is not None:
        w.append("a.ts <= ?")
        p.append(date_to)
    for aid, iid, ts, typ, data, loc, ev, vpath in con.execute(
            f"SELECT a.id, a.item_id, a.ts, a.type, a.data, a.locator, i.evidence_id, i.vpath FROM artifacts a "
            f"JOIN items i ON i.id = a.item_id WHERE {' AND '.join(w)}", p):
        if typ in L.TAKEOUT_TYPES and (loc or "").startswith("takeout:"):
            continue                                       # already a gps source of locations.collect
        d = jloads(data, {}) or {}
        if not isinstance(d, dict):
            continue
        lat, lon = _num(_first(d, LAT_KEYS)), _num(_first(d, LON_KEYS))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            continue
        if _party_match(d, keys):
            attr = "party"
        elif ev in devs:
            attr = "device"
        else:
            continue
        tb = d.get("time_basis")
        out.append({"kind": "gps", "t": ts, "lat": lat, "lon": lon, "acc": _num(_first(d, ACC_KEYS)),
                    "artifact_id": aid, "item_id": iid, "evidence_id": ev, "vpath": vpath, "source": typ,
                    "basis": f"{typ} record with coordinates", "attribution": attr,
                    "time_basis": tb or "record time", "time_uncertain": _uncertain(tb), "span": 0})
    return out


def _network(con, devs: set, date_from, date_to, kinds) -> list[dict]:
    if not devs:
        return []
    out = []
    q = (f"SELECT a.id, a.item_id, a.ts, a.type, a.data, i.evidence_id, i.vpath FROM artifacts a JOIN items i "
         f"ON i.id = a.item_id WHERE i.evidence_id IN ({qmarks(len(devs))}) AND (a.data LIKE '%bssid%' OR "
         f"a.data LIKE '%\"mcc\"%' OR a.data LIKE '%\"cgi\"%' OR a.data LIKE '%\"ecgi\"%')")
    for aid, iid, ts, typ, data, ev, vpath in con.execute(q, sorted(devs)):
        d = jloads(data, {}) or {}
        if not isinstance(d, dict):
            continue
        base = {"artifact_id": aid, "item_id": iid, "evidence_id": ev, "vpath": vpath, "source": typ,
                "attribution": "device", "time_basis": d.get("time_basis") or "record time", "span": 0,
                "lat": _num(d.get("lat")), "lon": _num(d.get("lon")), "acc": _num(_first(d, ACC_KEYS))}
        if "wifi" in kinds:
            seen = set()
            b = _bssid(d.get("bssid"))
            t = _num(d.get("last_joined_ts")) or ts
            if b and t:
                out.append({**base, "kind": "wifi", "t": t, "key": b,
                            "basis": f"Wi-Fi access point {b}" + (f" ({d.get('ssid')})" if d.get("ssid") else ""),
                            "time_uncertain": False})
                seen.add((b, t))
            for e in d.get("bss_list") or []:
                if not isinstance(e, dict):
                    continue
                b2 = _bssid(e.get("bssid"))
                t2 = _epoch(e.get("last_associated"))
                if b2 and t2 and (b2, t2) not in seen:
                    seen.add((b2, t2))
                    out.append({**base, "kind": "wifi", "t": t2, "key": b2, "time_uncertain": False,
                                "basis": f"Wi-Fi access point {b2} (last associated)"
                                         + (f" ({d.get('ssid')})" if d.get("ssid") else "")})
        if "cell" in kinds:
            ck = _cell_key(d)
            if ck and ts:
                out.append({**base, "kind": "cell", "t": ts, "key": ck, "basis": f"cell {ck[5:] if ck.startswith('cell:') else ck}",
                            "time_uncertain": _uncertain(d.get("time_basis"))})
    return out


def _bssid(v) -> str | None:
    s = str(v or "").strip().lower().replace("-", ":")
    if not re.fullmatch(r"[0-9a-f]{1,2}(:[0-9a-f]{1,2}){5}", s):
        return None
    s = ":".join(x.zfill(2) for x in s.split(":"))
    return None if s in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff") else s


def _epoch(v):
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        dt = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _hashes(con, fx: list[dict]):
    ids = sorted({f["item_id"] for f in fx})
    m = {}
    for part in chunks(ids):
        for iid, sha in con.execute(f"SELECT id, sha256 FROM items WHERE id IN ({qmarks(len(part))})", part):
            m[iid] = sha
    for f in fx:
        f["sha256"] = m.get(f["item_id"])


# ============================================================================ matching
def match(fa: list[dict], fb: list[dict], distance_m: float, window_s: float, use_accuracy: bool = False) -> dict:
    pairs, excluded = [], {"same_file": 0, "same_record": 0}
    truncated = False
    # gps
    ga = [f for f in fa if f["kind"] == "gps"]
    gb = [f for f in fb if f["kind"] == "gps"]
    tb = [f["t"] for f in gb]
    for a in ga:
        lo = bisect.bisect_left(tb, a["t"] - window_s)
        hi = bisect.bisect_right(tb, a["t"] + window_s)
        for b in gb[lo:hi]:
            d = haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
            lim = distance_m + ((a.get("acc") or 0) + (b.get("acc") or 0) if use_accuracy else 0)
            if d > lim:
                continue
            if a["artifact_id"] == b["artifact_id"] and a.get("span") == b.get("span"):
                excluded["same_record"] += 1
                continue
            if a.get("sha256") and a.get("sha256") == b.get("sha256"):
                excluded["same_file"] += 1
                continue
            pairs.append(("gps", a, b, d))
            if len(pairs) >= MAX_PAIRS:
                truncated = True
                break
        if truncated:
            break
    # wifi / cell: same key within the window
    for kind in ("wifi", "cell"):
        bk: dict[str, list[dict]] = {}
        for f in fb:
            if f["kind"] == kind:
                bk.setdefault(f["key"], []).append(f)
        for a in fa:
            if a["kind"] != kind:
                continue
            for b in bk.get(a["key"], ()):
                if abs(a["t"] - b["t"]) <= window_s and a["artifact_id"] != b["artifact_id"]:
                    pairs.append((kind, a, b, None))
    pairs.sort(key=lambda p: (min(p[1]["t"], p[2]["t"]), p[1]["artifact_id"], p[2]["artifact_id"]))
    meetings: list[dict] = []
    cur = None
    for kind, a, b, d in pairs:
        t0, t1 = min(a["t"], b["t"]), max(a["t"], b["t"])
        if cur is not None and t0 - cur["_end"] <= window_s:
            cur["_pairs"].append((kind, a, b, d))
            cur["_end"] = max(cur["_end"], t1)
            continue
        cur = {"_start": t0, "_end": t1, "_pairs": [(kind, a, b, d)]}
        meetings.append(cur)
    out = [_meeting(i + 1, m) for i, m in enumerate(meetings[:MAX_MEETINGS])]
    return {"meetings": out, "pairs": len(pairs), "excluded": excluded, "truncated": truncated or
            len(meetings) > MAX_MEETINGS}


def _side(f: dict) -> dict:
    return {k: f.get(k) for k in ("kind", "lat", "lon", "acc", "artifact_id", "item_id", "evidence_id", "vpath",
                                  "source", "basis", "attribution", "time_basis", "time_uncertain", "sha256", "key")} | {
        "ts": iso(f["t"]), "attribution_label": {"wifi": "Wi-Fi known-network record of the device",
                                                 "cell": "cell record of the device"}.get(
            f["kind"], ATTR_LABEL.get(f["attribution"], f["attribution"]))}


def _meeting(n: int, m: dict) -> dict:
    ps = m["_pairs"]
    gps = [p for p in ps if p[0] == "gps"]
    kinds = sorted({p[0] for p in ps})
    best = min(gps, key=lambda p: (p[3], abs(p[1]["t"] - p[2]["t"]))) if gps else ps[0]
    out = {"n": n, "start": iso(m["_start"]), "end": iso(m["_end"]), "kinds": kinds, "pairs": len(ps),
           "time_uncertain": any(p[1]["time_uncertain"] or p[2]["time_uncertain"] for p in ps),
           "attributions": sorted({p[1]["attribution"] for p in ps} | {p[2]["attribution"] for p in ps})}
    if gps:
        lat = sum((p[1]["lat"] + p[2]["lat"]) / 2 for p in gps) / len(gps)
        lon = sum((p[1]["lon"] + p[2]["lon"]) / 2 for p in gps) / len(gps)
        out.update(lat=round(lat, 6), lon=round(lon, 6), min_distance_m=round(best[3], 1),
                   min_dt_s=round(abs(best[1]["t"] - best[2]["t"]), 1), place=L.nearest_place(lat, lon),
                   maps_url=L.maps_url(round(lat, 6), round(lon, 6)))
    else:
        out.update(lat=None, lon=None, min_distance_m=None, min_dt_s=round(abs(best[1]["t"] - best[2]["t"]), 1),
                   place=None, maps_url=None, network=best[1].get("key"))
    out["evidence"] = [{"kind": k, "distance_m": None if d is None else round(d, 1), "dt_s": round(abs(a["t"] - b["t"]), 1),
                        "a": _side(a), "b": _side(b)} for k, a, b, d in sorted(
        ps, key=lambda p: (p[3] if p[3] is not None else 1e12, abs(p[1]["t"] - p[2]["t"])))[:12]]
    return out


# ============================================================================ API helpers
def _params(a, b, distance_m, window_min, date_from, date_to, kinds, use_accuracy) -> dict:
    if not 1 <= float(distance_m) <= 100_000:
        _bad("distance_m must be between 1 and 100000")
    if not 0 <= float(window_min) <= 7 * 24 * 60:
        _bad("window_min must be between 0 and 10080 (7 days)")
    ks = tuple(k for k in (kinds or "gps,wifi,cell").split(",") if k in ("gps", "wifi", "cell")) or ("gps",)
    return {"a": a, "b": b, "distance_m": float(distance_m), "window_min": float(window_min),
            "date_from": date_from or None, "date_to": date_to or None, "kinds": list(ks),
            "use_accuracy": bool(use_accuracy), "engine_version": VERSION, "tool_version": TOOL_VERSION}


def colocate(con, prm: dict) -> dict:
    df = time_param(prm["date_from"], "date_from")
    dt = time_param(prm["date_to"], "date_to", end=True)
    sa, sb = subject(con, prm["a"]), subject(con, prm["b"])
    fa = fixes(con, sa, df, dt, tuple(prm["kinds"]))
    fb = fixes(con, sb, df, dt, tuple(prm["kinds"]))
    notes = [NOTE]
    shared = set(sa["devices"]) & set(sb["devices"])
    if shared:
        notes.append(f"Both subjects are linked to the same evidence ({', '.join(map(str, sorted(shared)))}); records "
                     f"of that evidence count for both and identical records are excluded.")
    res = match(fa, fb, prm["distance_m"], prm["window_min"] * 60, prm["use_accuracy"])
    count = lambda fx: {k: sum(1 for f in fx if f["kind"] == k) for k in ("gps", "wifi", "cell")}  # noqa: E731
    ca, cb = count(fa), count(fb)
    if "cell" in prm["kinds"] and not (ca["cell"] or cb["cell"]):
        notes.append("No cell-identity records were found for either subject (cell matching not possible).")
    if not (fa and fb):
        notes.append("At least one subject has no location records with a time in the range - nothing to compare.")
    return {"params": prm, "a": {"spec": sa["spec"], "label": sa["label"], "devices": sa["devices"]},
            "b": {"spec": sb["spec"], "label": sb["label"], "devices": sb["devices"]},
            "fixes": {"a": ca, "b": cb}, "meetings": res["meetings"], "pairs": res["pairs"],
            "excluded": res["excluded"], "truncated": res["truncated"], "notes": notes}


def _owner_maps(con) -> tuple[dict, dict]:
    """evidence id -> [(person id, name)], comm key -> (person id, name) for active persons."""
    ev_p: dict[int, list] = {}
    key_p: dict[str, tuple] = {}
    for pid, name, kind, value, disp in con.execute(
            "SELECT p.id, p.name, pi.kind, pi.value, pi.display FROM persons p JOIN person_identifiers pi "
            "ON pi.person_id = p.id WHERE p.status='active'"):
        if kind == "device":
            ev_p.setdefault(int(value), []).append((pid, name))
        elif kind == "custodian":
            for (ev,) in con.execute("SELECT e.id FROM evidence e JOIN custodians c ON c.id = e.custodian_id "
                                     "WHERE c.name=?", (value,)):
                ev_p.setdefault(ev, []).append((pid, name))
        for k in G.comm_keys(kind, value):
            key_p[k] = (pid, name)
        if kind == "name":
            key_p["n:" + (disp or value).casefold()] = (pid, name)
    return ev_p, key_p


def near(con, lat: float, lon: float, radius_m: float, date_from, date_to) -> dict:
    df = time_param(date_from, "date_from")
    dt = time_param(date_to, "date_to", end=True)
    ev_p, key_p = _owner_maps(con)
    devs = {r[0]: (r[1] + (f" ({r[2]})" if r[2] else "")) for r in con.execute(
        "SELECT e.id, e.label, c.name FROM evidence e LEFT JOIN custodians c ON c.id = e.custodian_id")}
    recs = L.collect(con, date_from=df, date_to=dt)
    hits = []
    for r in recs:
        d = haversine_m(lat, lon, r["lat"], r["lon"])
        if d > radius_m:
            continue
        if r["source"] == "chat":
            snd = str(r.get("sender") or "")
            if snd == "(device owner)":
                ps = ev_p.get(r.get("evidence_id")) or []
                subj = [f"person:{p}" for p, _ in ps] or [f"evidence:{r.get('evidence_id')}"]
                labels = [n for _, n in ps] or [devs.get(r.get("evidence_id"), "?") + " (device owner)"]
            else:
                c = G.classify(snd)
                hit = (key_p.get(G.comm_keys(c[0], c[1])[0]) if c and G.comm_keys(c[0], c[1]) else None) or \
                    key_p.get("n:" + snd.casefold())
                subj = [f"person:{hit[0]}"] if hit else [f"sender:{snd}"]
                labels = [hit[1]] if hit else [snd or "(unknown sender)"]
            attr = "shared_by"
        else:
            ps = ev_p.get(r.get("evidence_id")) or []
            subj = [f"person:{p}" for p, _ in ps] or [f"evidence:{r.get('evidence_id')}"]
            labels = [n for _, n in ps] or [devs.get(r.get("evidence_id"), f"Evidence {r.get('evidence_id')}")]
            attr = "picture" if r["source"] in ("exif", "video") else "device"
        f = _fix_from_loc(r, attr)
        f["distance_m"] = round(d, 1)
        for s, lb in zip(subj, labels):
            hits.append((s, lb, f))
    groups: dict[str, dict] = {}
    for s, lb, f in hits:
        g = groups.setdefault(s, {"subject": s, "label": lb, "fixes": 0, "closest_m": None, "_first": None,
                                  "_last": None, "evidence": [], "attributions": set(), "time_uncertain": False})
        g["fixes"] += 1
        g["closest_m"] = f["distance_m"] if g["closest_m"] is None else min(g["closest_m"], f["distance_m"])
        if f["t"] is not None:
            g["_first"] = f["t"] if g["_first"] is None else min(g["_first"], f["t"])
            g["_last"] = f["t"] if g["_last"] is None else max(g["_last"], f["t"])
        g["attributions"].add(f["attribution"])
        g["time_uncertain"] |= f["time_uncertain"]
        if len(g["evidence"]) < 20:
            g["evidence"].append({**_side(f), "distance_m": f["distance_m"], "ts": iso(f["t"])})
    out = []
    for g in groups.values():
        g["first"], g["last"] = iso(g.pop("_first")), iso(g.pop("_last"))
        g["attributions"] = sorted(g["attributions"])
        out.append(g)
    out.sort(key=lambda g: (g["closest_m"], g["label"]))
    return {"params": {"lat": lat, "lon": lon, "radius_m": radius_m, "date_from": date_from, "date_to": date_to,
                       "engine_version": VERSION, "tool_version": TOOL_VERSION},
            "place": L.nearest_place(lat, lon), "maps_url": L.maps_url(lat, lon), "subjects": out,
            "fixes": len(hits), "notes": [NOTE, "Only records with coordinates are used here (Wi-Fi / cell records "
                                                "without a position cannot be placed)."]}


# ============================================================================ export
def _rows_pair(res: dict) -> list[list[str]]:
    rows = []
    for m in res["meetings"]:
        where = (f"{m['lat']:.5f}, {m['lon']:.5f}" + (f" (near {m['place']['name']}, {m['place']['distance_km']} km)"
                                                      if m.get("place") else "")) if m.get("lat") is not None \
            else f"{', '.join(m['kinds'])}: {m.get('network') or ''}"
        ev = "\n".join(
            f"{e['kind']}: A art.{e['a']['artifact_id']} {e['a']['ts']} ({e['a']['attribution_label']}) / "
            f"B art.{e['b']['artifact_id']} {e['b']['ts']} ({e['b']['attribution_label']})"
            + (f" · {e['distance_m']} m" if e["distance_m"] is not None else "") for e in m["evidence"][:4])
        rows.append([str(m["n"]), f"{m['start']} – {m['end']}", where,
                     "—" if m.get("min_distance_m") is None else f"{m['min_distance_m']} m",
                     f"{m['min_dt_s']:.0f} s", str(m["pairs"]) + (" · time uncertain" if m["time_uncertain"] else ""),
                     ev])
    return rows


HEAD_PAIR = ["#", "Time (UTC)", "Where", "Closest", "Closest Δt", "Pairs", "Records (A / B)"]


def export(case, body: dict, actor: str | None) -> dict:
    fmt = str(body.get("format") or "docx").lower()
    if fmt not in ("docx", "pdf", "xlsx"):
        _bad("format must be docx, pdf or xlsx")
    con = case.db
    mode = body.get("mode") or "pair"
    if mode == "near":
        lat, lon = _num(body.get("lat")), _num(body.get("lon"))
        if lat is None or lon is None:
            _bad("lat and lon are required")
        res = near(con, lat, lon, float(body.get("radius_m") or 200), body.get("date_from"), body.get("date_to"))
        title = f"Who was near {lat:.5f}, {lon:.5f}"
        head = ["Subject", "Records", "Closest (m)", "First (UTC)", "Last (UTC)", "Basis", "Records (artifact · time)"]
        rows = [[g["label"], str(g["fixes"]), str(g["closest_m"]), g["first"] or "", g["last"] or "",
                 ", ".join(ATTR_LABEL.get(a, a) for a in g["attributions"]) + (" · time uncertain" if g["time_uncertain"] else ""),
                 "\n".join(f"art.{e['artifact_id']} {e['ts']} {e['distance_m']} m" for e in g["evidence"][:5])]
                for g in res["subjects"]]
    else:
        prm = _params(body.get("a"), body.get("b"), body.get("distance_m", 100), body.get("window_min", 30),
                      body.get("date_from"), body.get("date_to"), body.get("kinds"), body.get("use_accuracy"))
        res = colocate(con, prm)
        title = f"Co-location: {res['a']['label']} / {res['b']['label']}"
        head, rows = HEAD_PAIR, _rows_pair(res)
    gen = time.time()
    params_text = json.dumps(res["params"], ensure_ascii=False, sort_keys=True)
    if fmt == "xlsx":
        data = _xlsx(con, title, head, rows, res, gen, actor)
    else:
        from .persons_profile import render_table_doc
        data = render_table_doc(con, fmt, title, [("Parameters", params_text), *[("Note", n) for n in res["notes"]]],
                                [(title, head, rows)], gen)
    out_dir = os.path.join(case.path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    name = f"colocation-{datetime.fromtimestamp(gen, timezone.utc):%Y%m%d-%H%M%S}.{fmt}"
    path = os.path.join(out_dir, name)
    with open(path + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(path + ".tmp", path)
    sha = hashlib.sha256(data).hexdigest()
    case.audit("colocation.export", actor=actor, target=name, detail={
        "mode": mode, "format": fmt, "file": name, "sha256": sha, "bytes": len(data), "params": res["params"],
        "rows": len(rows)})
    return {"file": name, "sha256": sha, "bytes": len(data), "format": fmt, "rows": len(rows)}


def _xlsx(con, title, head, rows, res, gen, actor) -> bytes:
    import tempfile

    from .xlsx_export import Book, col
    from .report_render.common import resolve_tz
    tz, label = resolve_tz("UTC")
    book = Book(tz, label)
    sh = book.sheet("Co-location", [col(f"c{i}", h, "long" if i == len(head) - 1 else "text") for i, h in enumerate(head)])
    for r in rows:
        sh.append(r)
    ci = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    book.write_source([("Export", title), ("Case", ci.get("name")), ("Tool", f"{TOOL_NAME} {TOOL_VERSION}"),
                       ("Generated at (UTC)", datetime.fromtimestamp(gen, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")),
                       ("Generated by", actor or "(not recorded)"), ("Parameters", res["params"]),
                       *[("Note", n) for n in res["notes"]],
                       ("File integrity", "The SHA-256 of this workbook is recorded in the case audit log "
                                          "(action 'colocation.export').")])
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as fh:
        tmp = fh.name
    try:
        book.save(tmp)
        with open(tmp, "rb") as fh:
            return fh.read()
    finally:
        os.remove(tmp)


# ============================================================================ endpoints
@router.get("/cases/{c}/colocation/subjects")
def get_subjects(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return subjects(case.db)


@router.get("/cases/{c}/colocation")
def get_colocation(c: str, request: Request, a: str, b: str, distance_m: float = 100, window_min: float = 30,
                   date_from: str | None = None, date_to: str | None = None, kinds: str = "gps,wifi,cell",
                   use_accuracy: bool = False):
    prm = _params(a, b, distance_m, window_min, date_from, date_to, kinds, use_accuracy)
    with state_of(request).ro(c) as case:
        return colocate(case.db, prm)


@router.get("/cases/{c}/colocation/near")
def get_near(c: str, request: Request, lat: float, lon: float, radius_m: float = 200, date_from: str | None = None,
             date_to: str | None = None):
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        _bad("lat / lon out of range")
    if not 1 <= radius_m <= 100_000:
        _bad("radius_m must be between 1 and 100000")
    with state_of(request).ro(c) as case:
        return near(case.db, lat, lon, radius_m, date_from, date_to)


@router.post("/cases/{c}/colocation/export")
def post_export(c: str, request: Request, body: dict = Body(...)):
    st = state_of(request)
    with st.rw(c) as case:
        return export(case, body or {}, actor_of(request))
