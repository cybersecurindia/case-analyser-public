"""Google Takeout examination (artifacts written by analyser/extract/parsers/takeout).

All Takeout artifacts have a locator starting with ``takeout:`` and ``data.product``. Every endpoint accepts
``evidence_id`` so several Takeouts in one case (e.g. two accounts) are examined separately.

  GET /api/cases/{c}/takeout/summary            per evidence: Takeout roots, account e-mails, product folders
                                                (localised names kept), products with artifact counts / date ranges
  GET /api/cases/{c}/takeout/profile            PERSON PROFILE (DERIVED): every name, e-mail, phone, username,
                                                address, payment ID, ID number, device and IP the account holder
                                                typed or used, each with first/last seen and its source artifacts
  GET /api/cases/{c}/takeout/journeys           reconstructed journeys (DERIVED) + their source autofill artifacts
  GET /api/cases/{c}/takeout/autofill           autofill entries (class facets, q, class filter, paging)
  GET /api/cases/{c}/takeout/activity           My Activity / searches / Google Pay (product + action facets)
  GET /api/cases/{c}/takeout/places             location visits + trips (nearest gazetteer place, derived)
  GET /api/cases/{c}/takeout/accounts           logins (IP, device, place), sync devices, subscriber info

Ingest finalise links Photos / Drive metadata sidecars to the file they describe (table takeout_links) and, when
a photo has no EXIF GPS but its sidecar has geoData, adds a ``media.gps`` artifact ON THE SIDECAR item (locator
``takeout:photos-sidecar:geoData``) so the photo's position appears on the Locations page. Nothing else is written.
"""
from __future__ import annotations

import json
import re
import time
from collections import defaultdict

from fastapi import APIRouter, HTTPException, Request

from analyser.api.state import state_of
from analyser.api.util import iso, qmarks, time_param

router = APIRouter()

TK = "a.locator LIKE 'takeout:%'"
MAX_PAGE = 1000
DERIVED_NOTE = ("DERIVED from Google Takeout records: values the account holder typed (Chrome autofill), "
                "account records and logins. Each value links to the artifacts it came from; verify before relying "
                "on it.")


def _ev_clause(evidence_id: int | None, alias: str = "i") -> tuple[str, list]:
    if evidence_id is None:
        return "", []
    return f" AND {alias}.evidence_id = ?", [evidence_id]


def _rows(con, sql: str, params) -> list:
    return con.execute(sql, params).fetchall()


def _d(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except (ValueError, TypeError):
        return {}
    return v if isinstance(v, dict) else {}


def _page(page: int, page_size: int) -> tuple[int, int]:
    return max(1, page or 1), min(MAX_PAGE, max(1, page_size or 100))


def _art(r) -> dict:
    aid, iid, typ, ts, title, data, loc = r[:7]
    out = {"artifact_id": aid, "item_id": iid, "type": typ, "ts": iso(ts), "title": title, "data": _d(data),
           "locator": loc}
    if len(r) > 7:
        out["item_name"] = r[7]
    if len(r) > 8:
        out["evidence_id"] = r[8]
    return out


ACOLS = "a.id, a.item_id, a.type, a.ts, a.title, a.data, a.locator, i.name, i.evidence_id"


# ======================================================================= summary
def _roots(con, ev_id: int) -> list[dict]:
    """Takeout root folders of an evidence: folders named 'Takeout' (any case) or holding archive_browser.html."""
    roots = {}
    for iid, vpath, name in con.execute(
            "SELECT id, vpath, name FROM items WHERE evidence_id = ? AND is_dir = 1 AND lower(name) = 'takeout'",
            (ev_id,)):
        roots[vpath] = {"item_id": iid, "vpath": vpath, "name": name, "basis": "folder named 'Takeout'"}
    for iid, vpath, pid in con.execute(
            "SELECT id, vpath, parent_id FROM items WHERE evidence_id = ? AND lower(name) = 'archive_browser.html'",
            (ev_id,)):
        pv = vpath.rsplit("/", 1)[0]
        pr = con.execute("SELECT id, name FROM items WHERE id = ?", (pid,)).fetchone()
        roots.setdefault(pv, {"item_id": pr[0] if pr else None, "vpath": pv, "name": pr[1] if pr else pv,
                              "basis": "contains archive_browser.html", "index_item_id": iid})
        roots[pv]["index_item_id"] = iid
    return list(roots.values())


def _folders(con, root: dict) -> list[dict]:
    out = []
    if root.get("item_id") is None:
        return out
    for iid, name, vpath in con.execute("SELECT id, name, vpath FROM items WHERE parent_id = ? AND is_dir = 1 "
                                        "ORDER BY name COLLATE NOCASE", (root["item_id"],)):
        like = vpath.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
        n, sz = con.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM items WHERE vpath LIKE ? ESCAPE '\\' "
                            "AND is_dir = 0", (like,)).fetchone()
        out.append({"item_id": iid, "name": name, "files": n, "bytes": sz})
    return out


def _accounts(con, ev_id: int) -> list[str]:
    emails = set()
    for (data,) in con.execute(f"SELECT a.data FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {TK} AND "
                               f"a.type IN ('takeout.archive', 'account.info') AND i.evidence_id = ?", (ev_id,)):
        d = _d(data)
        for e in d.get("emails") or []:
            emails.add(str(e).lower())
    for (name,) in con.execute("SELECT name FROM items WHERE evidence_id = ? AND (name LIKE '%@%.SubscriberInfo.html' "
                               "OR name LIKE '%@%.ics' OR name LIKE '%@%.ChangeHistory.html')", (ev_id,)):
        for suf in (".subscriberinfo.html", ".changehistory.html", ".ics"):
            if name.lower().endswith(suf) and re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
                                                           name[:-len(suf)]):
                emails.add(name[:-len(suf)].lower())
    return sorted(emails)


def summary(con, evidence_id: int | None = None) -> dict:
    evs = {r[0]: {"evidence_id": r[0], "label": r[1], "custodian": r[2]} for r in con.execute(
        "SELECT e.id, e.label, c.name FROM evidence e LEFT JOIN custodians c ON c.id = e.custodian_id")}
    ew, ep = _ev_clause(evidence_id)
    prod: dict = defaultdict(lambda: defaultdict(lambda: {"artifacts": 0, "first": None, "last": None,
                                                          "by_type": {}, "items": 0}))
    for ev, product, typ, n, lo, hi, items in con.execute(
            f"SELECT i.evidence_id, COALESCE(json_extract(a.data, '$.product'), 'Other'), a.type, COUNT(*), "
            f"MIN(a.ts), MAX(a.ts), COUNT(DISTINCT a.item_id) FROM artifacts a JOIN items i ON i.id = a.item_id "
            f"WHERE {TK}{ew} GROUP BY 1, 2, 3", ep):
        p = prod[ev][product]
        p["artifacts"] += n
        p["by_type"][typ] = n
        p["items"] += items
        if lo is not None:
            p["first"] = lo if p["first"] is None else min(p["first"], lo)
        if hi is not None:
            p["last"] = hi if p["last"] is None else max(p["last"], hi)
    out = []
    for ev_id in sorted(set(prod) | ({evidence_id} if evidence_id in evs else set())):
        roots = _roots(con, ev_id)
        if not roots and not prod.get(ev_id):
            continue
        products = [{"product": k, "artifacts": v["artifacts"], "items": v["items"], "by_type": v["by_type"],
                     "first": iso(v["first"]), "last": iso(v["last"])}
                    for k, v in sorted(prod[ev_id].items(), key=lambda kv: -kv[1]["artifacts"])]
        folders = []
        for r in roots:
            folders += [{**f, "root": r["vpath"]} for f in _folders(con, r)]
        tot = sum(p["artifacts"] for p in products)
        lo = min((p["first"] for p in products if p["first"]), default=None)
        hi = max((p["last"] for p in products if p["last"]), default=None)
        out.append({**evs.get(ev_id, {"evidence_id": ev_id}), "roots": roots, "accounts": _accounts(con, ev_id),
                    "products": products, "folders": folders, "artifacts": tot, "first": lo, "last": hi})
    return {"evidences": out, "total_artifacts": sum(e["artifacts"] for e in out)}


@router.get("/cases/{c}/takeout/summary")
def get_summary(c: str, request: Request, evidence_id: int | None = None):
    with state_of(request).ro(c) as case:
        return summary(case.db, evidence_id)


# ======================================================================= person profile
KIND_LABEL = {"name": "Names", "email": "E-mail addresses", "phone": "Phone numbers", "username": "Usernames / logins",
              "address": "Addresses", "payment": "Payment identifiers", "id_number": "ID numbers",
              "dob": "Dates of birth", "device": "Devices", "ip": "IP addresses", "credential_hint": "Credential hints"}
KIND_ORDER = list(KIND_LABEL)
ID_TYPES = {"pan", "aadhaar", "aadhaar_vid", "passport", "voter_id", "driving_licence", "vehicle"}


def _norm(kind: str, v: str) -> str:
    v = " ".join(str(v).split())
    if kind == "phone":
        d = re.sub(r"\D", "", v)
        return d[-10:] if len(d) >= 10 else d
    if kind in ("email", "username", "payment", "ip"):
        return v.lower()
    return v.casefold()


class _Profile:
    def __init__(self):
        self.vals: dict = {}

    def add(self, kind: str, value, ts_first, ts_last, src: dict, sub: str | None = None):
        if value is None or str(value).strip() == "" or len(str(value)) > 300:
            return
        value = " ".join(str(value).split())
        key = (kind, _norm(kind, value))
        e = self.vals.get(key)
        if e is None:
            e = self.vals[key] = {"kind": kind, "value": value, "subtypes": [], "first_seen": None, "last_seen": None,
                                  "count": 0, "sources": [], "source_count": 0, "products": []}
        e["count"] += 1
        if sub and sub not in e["subtypes"]:
            e["subtypes"].append(sub)
        p = src.get("product")
        if p and p not in e["products"]:
            e["products"].append(p)
        for t in (ts_first, ts_last):
            if t is None:
                continue
            e["first_seen"] = t if e["first_seen"] is None else min(e["first_seen"], t)
            e["last_seen"] = t if e["last_seen"] is None else max(e["last_seen"], t)
        e["source_count"] += 1
        if len(e["sources"]) < 12 and not any(s["artifact_id"] == src["artifact_id"] for s in e["sources"]):
            e["sources"].append(src)


def _t(s) -> float | None:
    from analyser.api.util import parse_time
    try:
        return parse_time(s) if s else None
    except (ValueError, TypeError, OverflowError):
        return None


def profile(con, evidence_id: int | None = None) -> dict:
    ew, ep = _ev_clause(evidence_id)
    P = _Profile()
    types = ("chrome.autofill", "chrome.autofill.profile", "account.info", "account.login", "account.device",
             "takeout.archive", "payment.transaction")
    for aid, iid, typ, ts, title, data, loc, name, ev in _rows(
            con, f"SELECT {ACOLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {TK} AND a.type IN "
                 f"({qmarks(len(types))}){ew} ORDER BY a.id", (*types, *ep)):
        d = _d(data)
        src = {"artifact_id": aid, "item_id": iid, "item_name": name, "type": typ, "evidence_id": ev,
               "product": d.get("product"), "label": None}
        if typ == "chrome.autofill":
            cls, sub, val = d.get("class"), d.get("subtype"), d.get("value")
            t1, t2 = _t(d.get("first_used")) or ts, _t(d.get("last_used")) or ts
            src["label"] = f"Chrome autofill field '{d.get('field')}'"
            kind = None
            if cls == "identity":
                kind = "dob" if sub == "date_of_birth" else "id_number" if sub in ID_TYPES else \
                    "name" if sub == "name" else None
            elif cls == "contact":
                kind = sub if sub in ("email", "phone") else None
            elif cls == "account":
                kind = "email" if sub == "email" else "phone" if sub == "phone" else "username"
                if kind != "username":
                    P.add("username", val, t1, t2, src, f"login ({sub})")
            elif cls == "payment":
                kind = "payment"
            elif cls == "address":
                kind = "address"
            elif cls == "credential_hint":
                kind = "credential_hint"
            if kind:
                P.add(kind, val, t1, t2, src, sub)
        elif typ == "chrome.autofill.profile":
            src["label"] = f"Chrome {d.get('section') or 'autofill profile'}"
            tl = _t(d.get("last_used")) or ts
            tm = _t(d.get("modified"))
            for k in ("name", "email", "phone", "address", "company"):
                if d.get(k):
                    P.add({"company": "name"}.get(k, k), d[k], tm or tl, tl, src, "company" if k == "company" else "profile")
            if d.get("card"):
                P.add("payment", d["card"], tm or tl, tl, src, "card")
        elif typ == "account.info":
            src["label"] = "Google Account subscriber info"
            if d.get("name"):
                P.add("name", d["name"], ts, ts, src, "account name")
            for e in d.get("emails") or []:
                P.add("email", e, ts, ts, src, "account")
            for p in d.get("phones") or []:
                P.add("phone", p, ts, ts, src, "recovery")
            for ip in d.get("ips") or []:
                P.add("ip", ip, ts, ts, src, "terms of service")
        elif typ == "account.login":
            src["label"] = "Account access log"
            P.add("ip", d.get("ip"), ts, ts, src, "login")
            if d.get("device"):
                P.add("device", d["device"], ts, ts, src, "login")
        elif typ == "account.device":
            src["label"] = "Chrome sync device"
            P.add("device", d.get("device"), ts, ts, src, d.get("source"))
        elif typ == "takeout.archive":
            src["label"] = "Takeout archive index"
            for e in d.get("emails") or []:
                P.add("email", e, None, None, src, "archive owner")
        elif typ == "payment.transaction":
            ins = str(d.get("instrument") or "")
            m = re.search(r"[A-Za-z0-9._-]{2,}@[A-Za-z]{2,}", ins)
            if m:
                src["label"] = "Google Pay payment method"
                P.add("payment", m.group(0), ts, ts, src, "upi")
    groups = []
    for k in KIND_ORDER:
        vals = [v for (kind, _), v in P.vals.items() if kind == k]
        vals.sort(key=lambda v: (-v["source_count"], v["value"].casefold()))
        for v in vals:
            v["first_seen"], v["last_seen"] = iso(v["first_seen"]), iso(v["last_seen"])
        if vals:
            groups.append({"kind": k, "label": KIND_LABEL[k], "values": vals})
    accounts = []
    evs = [evidence_id] if evidence_id is not None else \
        [r[0] for r in con.execute(f"SELECT DISTINCT i.evidence_id FROM artifacts a JOIN items i ON i.id = a.item_id "
                                   f"WHERE {TK}")]
    for e in evs:
        accounts += _accounts(con, e)
    return {"derived": True, "basis": DERIVED_NOTE, "accounts": sorted(set(accounts)), "groups": groups,
            "total_values": sum(len(g["values"]) for g in groups)}


@router.get("/cases/{c}/takeout/profile")
def get_profile(c: str, request: Request, evidence_id: int | None = None):
    with state_of(request).ro(c) as case:
        return profile(case.db, evidence_id)


# ======================================================================= journeys
def journeys(con, evidence_id: int | None = None) -> list[dict]:
    ew, ep = _ev_clause(evidence_id)
    out = []
    ids_by_item: dict = {}
    for r in _rows(con, f"SELECT {ACOLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {TK} AND "
                        f"a.type = 'travel.journey'{ew} ORDER BY a.ts, a.id", ep):
        j = _art(r)
        iid = j["item_id"]
        if iid not in ids_by_item:
            ids_by_item[iid] = [x[0] for x in con.execute("SELECT id FROM artifacts WHERE item_id = ? ORDER BY id", (iid,))]
        ids = ids_by_item[iid]
        src = []
        for k in j["data"].get("source_indexes") or []:
            if 0 <= k < len(ids):
                src.append(ids[k])
        sources = []
        if src:
            for aid, ts, data in con.execute(f"SELECT id, ts, data FROM artifacts WHERE id IN ({qmarks(len(src))}) "
                                             f"AND type = 'chrome.autofill' ORDER BY ts, id", src):
                d = _d(data)
                sources.append({"artifact_id": aid, "ts": iso(ts), "field": d.get("field"), "value": d.get("value"),
                                "subtype": d.get("subtype")})
        j["sources"] = sources
        out.append(j)
    return out


@router.get("/cases/{c}/takeout/journeys")
def get_journeys(c: str, request: Request, evidence_id: int | None = None):
    with state_of(request).ro(c) as case:
        items = journeys(case.db, evidence_id)
    return {"derived": True, "basis": "Chrome autofill travel fields (from/to city, departure date, PNR, train / "
                                      "flight number, travellers) used within 15 minutes of each other are grouped "
                                      "into one booking session; the travel date is parsed from the text the user "
                                      "typed. Mode is a guess from field names and station / airport codes.",
            "total": len(items), "items": items}


# ======================================================================= autofill
@router.get("/cases/{c}/takeout/autofill")
def get_autofill(c: str, request: Request, evidence_id: int | None = None, cls: str | None = None,
                 q: str | None = None, page: int = 1, page_size: int = 200):
    page, page_size = _page(page, page_size)
    ew, ep = _ev_clause(evidence_id)
    base = f"FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {TK} AND a.type = 'chrome.autofill'{ew}"
    w, p = "", list(ep)
    if q and q.strip():
        w += " AND (json_extract(a.data, '$.value') LIKE ? OR json_extract(a.data, '$.field') LIKE ?)"
        p += [f"%{q.strip()}%"] * 2
    with state_of(request).ro(c) as case:
        con = case.db
        classes = {r[0]: r[1] for r in con.execute(
            f"SELECT json_extract(a.data, '$.class'), COUNT(*) {base}{w} GROUP BY 1", p)}
        cw, cp = w, list(p)
        if cls:
            cl = [x for x in cls.split(",") if x]
            cw += f" AND json_extract(a.data, '$.class') IN ({qmarks(len(cl))})"
            cp += cl
        total = con.execute(f"SELECT COUNT(*) {base}{cw}", cp).fetchone()[0]
        rows = con.execute(f"SELECT {ACOLS} {base}{cw} ORDER BY json_extract(a.data, '$.class'), "
                           f"json_extract(a.data, '$.last_used') DESC, a.id LIMIT ? OFFSET ?",
                           (*cp, page_size, (page - 1) * page_size)).fetchall()
    return {"total": total, "classes": classes, "page": page, "page_size": page_size,
            "items": [_art(r) for r in rows]}


# ======================================================================= activity
ACTIVITY_TYPES = ("activity.event", "web.search", "payment.transaction", "youtube.comment")


@router.get("/cases/{c}/takeout/activity")
def get_activity(c: str, request: Request, evidence_id: int | None = None, product: str | None = None,
                 action: str | None = None, q: str | None = None, date_from: str | None = None,
                 date_to: str | None = None, page: int = 1, page_size: int = 200, dir: str = "desc"):
    page, page_size = _page(page, page_size)
    ew, ep = _ev_clause(evidence_id)
    base = (f"FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {TK} AND a.type IN "
            f"({qmarks(len(ACTIVITY_TYPES))}){ew}")
    p = [*ACTIVITY_TYPES, *ep]
    w = ""
    df, dt = time_param(date_from, "date_from"), time_param(date_to, "date_to", True)
    if df is not None:
        w += " AND a.ts >= ?"
        p.append(df)
    if dt is not None:
        w += " AND a.ts <= ?"
        p.append(dt)
    if q and q.strip():
        w += " AND (a.title LIKE ? OR json_extract(a.data, '$.url') LIKE ?)"
        p += [f"%{q.strip()}%"] * 2
    with state_of(request).ro(c) as case:
        con = case.db
        products = [{"value": r[0], "count": r[1]} for r in con.execute(
            f"SELECT json_extract(a.data, '$.product'), COUNT(*) {base}{w} GROUP BY 1 ORDER BY 2 DESC", p)]
        pw, pp = w, list(p)
        if product:
            pl = [x for x in product.split(",") if x]
            pw += f" AND json_extract(a.data, '$.product') IN ({qmarks(len(pl))})"
            pp += pl
        actions = [{"value": r[0] or "other", "count": r[1]} for r in con.execute(
            f"SELECT CASE a.type WHEN 'web.search' THEN 'searched' WHEN 'payment.transaction' THEN 'payment' "
            f"WHEN 'youtube.comment' THEN 'commented' ELSE json_extract(a.data, '$.action') END, COUNT(*) "
            f"{base}{pw} GROUP BY 1 ORDER BY 2 DESC", pp)]
        if action:
            al = [x for x in action.split(",") if x]
            pw += (f" AND (CASE a.type WHEN 'web.search' THEN 'searched' WHEN 'payment.transaction' THEN 'payment' "
                   f"WHEN 'youtube.comment' THEN 'commented' ELSE COALESCE(json_extract(a.data, '$.action'), 'other') "
                   f"END) IN ({qmarks(len(al))})")
            pp += al
        total = con.execute(f"SELECT COUNT(*) {base}{pw}", pp).fetchone()[0]
        d = "ASC" if dir.lower() == "asc" else "DESC"
        rows = con.execute(f"SELECT {ACOLS} {base}{pw} ORDER BY a.ts IS NULL, a.ts {d}, a.id LIMIT ? OFFSET ?",
                           (*pp, page_size, (page - 1) * page_size)).fetchall()
    return {"total": total, "products": products, "actions": actions, "page": page, "page_size": page_size,
            "items": [_art(r) for r in rows]}


# ======================================================================= places
@router.get("/cases/{c}/takeout/places")
def get_places(c: str, request: Request, evidence_id: int | None = None, kind: str | None = None,
               page: int = 1, page_size: int = 300):
    from analyser.features.locations import maps_url, nearest_place
    page, page_size = _page(page, page_size)
    ew, ep = _ev_clause(evidence_id)
    types = ["location.visit", "location.trip", "maps.place"]
    if kind in ("visit", "trip", "saved"):
        types = [{"visit": "location.visit", "trip": "location.trip", "saved": "maps.place"}[kind]]
    base = f"FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {TK} AND a.type IN ({qmarks(len(types))}){ew}"
    with state_of(request).ro(c) as case:
        con = case.db
        counts = {r[0]: r[1] for r in con.execute(
            f"SELECT a.type, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {TK} AND a.type IN "
            f"('location.visit', 'location.trip', 'maps.place', 'location.point'){ew} GROUP BY 1", ep)}
        total = con.execute(f"SELECT COUNT(*) {base}", (*types, *ep)).fetchone()[0]
        rows = con.execute(f"SELECT {ACOLS} {base} ORDER BY a.ts IS NULL, a.ts DESC, a.id LIMIT ? OFFSET ?",
                           (*types, *ep, page_size, (page - 1) * page_size)).fetchall()
        pts = con.execute(f"SELECT MIN(a.ts), MAX(a.ts) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {TK} "
                          f"AND a.type = 'location.point'{ew}", ep).fetchone()
    items = []
    for r in rows:
        x = _art(r)
        d = x["data"]
        if isinstance(d.get("lat"), (int, float)) and isinstance(d.get("lon"), (int, float)):
            x["place"] = nearest_place(float(d["lat"]), float(d["lon"]))
            x["maps_url"] = maps_url(float(d["lat"]), float(d["lon"]))
        if isinstance(d.get("end_lat"), (int, float)) and isinstance(d.get("end_lon"), (int, float)):
            x["end_place"] = nearest_place(float(d["end_lat"]), float(d["end_lon"]))
        items.append(x)
    return {"total": total, "counts": counts, "points": {"count": counts.get("location.point", 0),
                                                         "first": iso(pts[0]), "last": iso(pts[1])},
            "place_basis": "nearest populated place from the offline gazetteer (derived; see distance_km)",
            "page": page, "page_size": page_size, "items": items}


# ======================================================================= accounts / logins
@router.get("/cases/{c}/takeout/accounts")
def get_accounts(c: str, request: Request, evidence_id: int | None = None, page: int = 1, page_size: int = 500):
    page, page_size = _page(page, page_size)
    ew, ep = _ev_clause(evidence_id)
    types = ("account.login", "account.device", "account.info", "chrome.extension")
    with state_of(request).ro(c) as case:
        rows = case.db.execute(f"SELECT {ACOLS} FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {TK} AND "
                               f"a.type IN ({qmarks(len(types))}){ew} ORDER BY a.ts IS NULL, a.ts DESC, a.id "
                               f"LIMIT ? OFFSET ?", (*types, *ep, page_size, (page - 1) * page_size)).fetchall()
    items = [_art(r) for r in rows]
    by = defaultdict(list)
    for x in items:
        by[x["type"]].append(x)
    return {"logins": by["account.login"], "devices": by["account.device"], "info": by["account.info"],
            "extensions": by["chrome.extension"]}


# ======================================================================= ingest finalise
_SIDE = re.compile(r"(?i)(\.supplemental-metadata|\.supplemental-me[a-z-]*|\.supp[a-z-]*)?(\(\d+\))?\.json$")


def link_sidecars(con) -> dict:
    """Link Photos / Drive metadata sidecars to the file they describe (same folder, by name) and add the photo's
    geoData as media.gps on the sidecar when the photo has no EXIF GPS of its own."""
    from analyser.ingest.job import flatten
    done = {r[0] for r in con.execute("SELECT sidecar_item_id FROM takeout_links")}
    linked = gps = 0
    for aid, iid, typ, ts, data, pid, sname in con.execute(
            "SELECT a.id, a.item_id, a.type, a.ts, a.data, i.parent_id, i.name FROM artifacts a "
            "JOIN items i ON i.id = a.item_id WHERE a.type IN ('photos.metadata', 'drive.metadata') AND "
            "a.locator LIKE 'takeout:%'").fetchall():
        if iid in done or pid is None:
            continue
        d = _d(data)
        want = (d.get("photo") or d.get("file") or "").strip()
        stem = _SIDE.sub("", sname)
        if sname.lower().endswith("-info.json"):
            stem = sname[:-len("-info.json")]
        sibs = con.execute("SELECT id, name FROM items WHERE parent_id = ? AND is_dir = 0 AND id != ?",
                           (pid, iid)).fetchall()
        target, basis = None, None
        for sid, nm in sibs:
            if want and nm == want:
                target, basis = sid, "sibling file named as the sidecar's title"
                break
        if target is None:
            for sid, nm in sibs:
                if nm == stem or (len(stem) >= 40 and nm.startswith(stem)):
                    target, basis = sid, "sibling file named as the sidecar without its .json suffix"
                    break
        if target is None:
            continue
        gid = None
        if typ == "photos.metadata" and isinstance(d.get("lat"), (int, float)) and isinstance(d.get("lon"), (int, float)):
            has = con.execute("SELECT 1 FROM artifacts WHERE item_id = ? AND type = 'media.gps' LIMIT 1",
                              (target,)).fetchone()
            if not has:
                tname = con.execute("SELECT name FROM items WHERE id = ?", (target,)).fetchone()[0]
                gd = {"lat": d["lat"], "lon": d["lon"], "alt": d.get("altitude_m"), "derived": True,
                      "source": "Google Photos JSON sidecar geoData (photo has no EXIF GPS)",
                      "photo_item_id": target, "photo_name": tname, "product": "Google Photos"}
                cur = con.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) "
                                  "VALUES (?,?,?,?,?,?,?)",
                                  (iid, "media.gps", "Picture", ts, f"GPS of {tname} (Takeout sidecar)",
                                   json.dumps(gd, ensure_ascii=False), "takeout:photos-sidecar:geoData"))
                gid = cur.lastrowid
                con.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)",
                            (gid, f"GPS of {tname} (Takeout sidecar)", flatten(gd)))
                gps += 1
        con.execute("INSERT OR REPLACE INTO takeout_links(sidecar_item_id, target_item_id, kind, basis, "
                    "gps_artifact_id, created_at) VALUES (?,?,?,?,?,?)", (iid, target, typ, basis, gid, time.time()))
        linked += 1
    return {"linked": linked, "gps_added": gps}


def on_ingest_finalise(case, actor):
    con = case.db
    if not con.execute("SELECT 1 FROM artifacts WHERE type IN ('photos.metadata', 'drive.metadata') LIMIT 1").fetchone():
        return None
    r = link_sidecars(con)
    if r["linked"]:
        case.audit("takeout.link_sidecars", actor, None, r)
    return r


@router.get("/cases/{c}/takeout/links")
def get_links(c: str, request: Request, item_id: int):
    """Sidecar <-> file links for an item (either side)."""
    with state_of(request).ro(c) as case:
        rows = case.db.execute("SELECT l.sidecar_item_id, l.target_item_id, l.kind, l.basis, l.gps_artifact_id, "
                               "s.name, t.name FROM takeout_links l JOIN items s ON s.id = l.sidecar_item_id "
                               "JOIN items t ON t.id = l.target_item_id WHERE l.sidecar_item_id = ? OR "
                               "l.target_item_id = ?", (item_id, item_id)).fetchall()
    if rows is None:
        raise HTTPException(404, "not found")
    return {"derived": True, "items": [{"sidecar_item_id": r[0], "target_item_id": r[1], "kind": r[2], "basis": r[3],
                                        "gps_artifact_id": r[4], "sidecar_name": r[5], "target_name": r[6]}
                                       for r in rows]}
