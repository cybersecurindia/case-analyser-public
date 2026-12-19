"""Cross-case intelligence (docs/validation/intel.md): a workstation-wide index of strong identifiers.

* Index: per case (opt-in; default ON in the full edition for cases that are not read-only / portable) the strong
  identifiers of the case (entities + device / USB serials from artifacts) are written to the shared store
  ``<data_dir>/intel.db`` (analyser.features.intel_store) - with item count, first / last seen and custodians, never
  evidence content. Card / Aadhaar numbers: keyed hash + last 4 only.
* Matching: after ingest finalise and on demand, identifiers of the current case that also occur in OTHER shared
  cases are listed as cross-case hits (live: the current case's identifiers are read from its own database, so an
  unshared case can still look up; looking up stores nothing). Another case's details (counts, dates, custodians,
  path) are shown only when that case folder is reachable from this workstation; otherwise only its name and the
  date it was registered. Other cases are never opened automatically.
* Global search: "where else have we seen +91XXXXXXXXXX?" across every shared case.

Every register / unregister / index / match / search is audited in the store's own audit table and, when a case is
involved, in the case audit trail (also for read-only cases: the audit trail records access, not case content).

Routes live under /api/intel/... (not /api/cases/{c}/...): nothing here changes case content, so read-only and
portable cases can be registered manually (the read-only guard refuses every non-GET request under /api/cases/{c}).
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, qmarks

from . import intel_store as store

router = APIRouter()

ENTITY_TYPES = ("phone", "email", "iban", "card", "upi", "btc", "eth", "imei", "aadhaar", "aadhaar_vid", "pan",
                "vehicle")
DATE_SQL = "COALESCE(i.doc_time, i.mtime)"
MAX_CUSTODIANS = 20
LOOKUP_NOTE = ("Derived: identifiers of this case that also occur in other cases registered in this workstation's "
               "intelligence index. A match means the same normalised identifier was extracted in both cases; it "
               "does not show that it refers to the same person or that the cases are connected.")


# ================================================================================================ case identity
def _info(con) -> dict:
    return {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}


def case_ident(con, path: str, case_id: str | None = None) -> dict:
    """Stable identity of a case for the store: its audit-chain id (random, created with the case, travels with it).
    A portable copy carries the source chain id as origin_key (same family - never reported as 'another case')."""
    info = _info(con)
    key = info.get("audit_chain_id") or ("p:" + hashlib.sha256(
        os.path.normcase(os.path.abspath(path)).encode("utf-8")).hexdigest()[:32])
    origin = None
    try:
        src = json.loads(info.get("audit_chain_source") or "null")
        origin = (src or {}).get("chain_id") if isinstance(src, dict) else None
    except ValueError:
        origin = None
    truthy = lambda v: str(v or "").strip().lower() in ("1", "true", "yes")  # noqa: E731
    try:
        created = float(info.get("created_at") or 0) or None
    except ValueError:
        created = None
    return {"case_key": key, "origin_key": origin, "case_id": case_id, "name": info.get("name") or case_id,
            "path": os.path.abspath(path), "created_at": created, "read_only": int(truthy(info.get("read_only"))),
            "portable": int(bool(info.get("portable_of"))), "intel_share": info.get("intel_share")}


def default_share(ident: dict) -> bool:
    """Default ON for the full edition; read-only / portable cases (and the reader edition) opt in manually."""
    from analyser.edition import is_reader
    return not is_reader() and not ident["read_only"] and not ident["portable"]


def share_state(scon, ident: dict) -> dict:
    r = store.case_row(scon, ident["case_key"])
    explicit = r is not None and r["share"] is not None
    if explicit:
        shared = bool(r["share"])
    elif ident.get("intel_share") in ("0", "1"):
        shared = ident["intel_share"] == "1"
    else:
        shared = default_share(ident)
    return {"case_key": ident["case_key"], "shared": shared, "explicit": explicit,
            "default": default_share(ident), "read_only": bool(ident["read_only"]),
            "portable": bool(ident["portable"]),
            "set_by": r["share_set_by"] if r is not None else None,
            "set_at": iso(r["share_set_at"]) if r is not None else None,
            "registered_at": iso(r["registered_at"]) if r is not None else None,
            "indexed_at": iso(r["indexed_at"]) if r is not None else None,
            "identifiers": (r["identifiers"] if r is not None and r["indexed_at"] else 0)}


# ================================================================================================ extraction
def _norm_serial(s) -> str:
    s = str(s or "").strip().lower()
    return re.sub(r"&\d$", "", s) if s[1:2] != "&" else s


def _public_ip(v: str) -> bool:
    try:
        return ipaddress.ip_address(v).is_global
    except ValueError:
        return False


def case_identifiers(con, include_ip: bool = False, item_ids: bool = False) -> dict[tuple[str, str], dict]:
    """(type, normalised value) -> {type, value, display, items, first_seen, last_seen, custodians, entity_id,
    [item_ids]} for every strong identifier of the case (entities + phone.device / win.usb artifacts)."""
    out: dict[tuple[str, str], dict] = {}
    types = list(ENTITY_TYPES) + (["ip"] if include_ip else [])
    try:
        rows = con.execute(
            f"SELECT e.id, e.type, e.value, e.display, COUNT(DISTINCT h.item_id), MIN({DATE_SQL}), MAX({DATE_SQL}), "
            f"GROUP_CONCAT(DISTINCT c.name) FROM entities e JOIN entity_hits h ON h.entity_id = e.id "
            f"JOIN items i ON i.id = h.item_id LEFT JOIN custodians c ON c.id = i.custodian_id "
            f"WHERE e.type IN ({qmarks(len(types))}) GROUP BY e.id", types).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for eid, t, v, d, n, first, last, cust in rows:
        if not v or (t == "ip" and not _public_ip(v)):
            continue
        out[(t, v)] = {"type": t, "value": v, "display": d or v, "items": n, "first_seen": first, "last_seen": last,
                       "custodians": sorted(set((cust or "").split(",")) - {""})[:MAX_CUSTODIANS], "entity_id": eid}
    if item_ids and out:
        by_eid = {x["entity_id"]: x for x in out.values()}
        for part in chunks(list(by_eid), 500):
            for eid, iid in con.execute(f"SELECT entity_id, item_id FROM entity_hits WHERE entity_id IN "
                                        f"({qmarks(len(part))}) ORDER BY item_id", part):
                by_eid[eid].setdefault("item_ids", []).append(iid)
    # device identifiers from parsed artifacts
    try:
        arts = con.execute(
            f"SELECT a.type, a.data, a.item_id, COALESCE(a.ts, {DATE_SQL}), c.name FROM artifacts a "
            f"JOIN items i ON i.id = a.item_id LEFT JOIN custodians c ON c.id = i.custodian_id "
            f"WHERE a.type IN ('phone.device', 'win.usb', 'remote.session', 'remote.tool')").fetchall()
    except sqlite3.OperationalError:
        arts = []
    from analyser.extract.entities import norm_phone
    for atype, data, iid, ts, cust in arts:
        try:
            d = json.loads(data or "{}")
        except ValueError:
            continue
        found: list[tuple[str, str, str]] = []
        if atype in ("remote.session", "remote.tool"):
            # remote-access tool IDs (AnyDesk / TeamViewer / RustDesk ...) and remote IPs (analyser/features/remote_access.py)
            from .remote_access import intel_identifiers
            found.extend(intel_identifiers(d, include_ip=include_ip))
        elif atype == "win.usb":
            s = _norm_serial(d.get("serial"))
            if len(s) >= 6 and not s.startswith("&"):
                found.append(("usb_serial", s, str(d.get("serial"))))
        else:
            imeis = d.get("imei") or []
            for v in (imeis if isinstance(imeis, list) else [imeis]):
                dg = re.sub(r"\D", "", str(v))
                if len(dg) in (14, 15):
                    found.append(("imei", dg, dg))
            if d.get("serial") and len(str(d["serial"]).strip()) >= 6:
                s = str(d["serial"]).strip()
                found.append(("device_serial", s.lower(), s))
            nums = d.get("phone_numbers") or []
            for v in (nums if isinstance(nums, list) else [nums]):
                p = norm_phone(str(v)) or (("+" + re.sub(r"\D", "", str(v))) if str(v).strip().startswith("+") else None)
                if p:
                    found.append(("phone", p, str(v)))
        for t, v, disp in found:
            x = out.get((t, v))
            if x is None:
                x = out[(t, v)] = {"type": t, "value": v, "display": disp, "items": 0, "first_seen": None,
                                   "last_seen": None, "custodians": [], "entity_id": None, "_items": set()}
            its = x.setdefault("_items", set())
            if iid not in its:
                its.add(iid)
                if x["entity_id"] is None:
                    x["items"] += 1
                if item_ids:
                    x.setdefault("item_ids", [])
                    if iid not in x["item_ids"]:
                        x["item_ids"].append(iid)
            if ts:
                x["first_seen"] = min(x["first_seen"] or ts, ts)
                x["last_seen"] = max(x["last_seen"] or ts, ts)
            if cust and cust not in x["custodians"] and len(x["custodians"]) < MAX_CUSTODIANS:
                x["custodians"].append(cust)
    for x in out.values():
        x.pop("_items", None)
    return out


def store_rows(scon, idents: dict) -> list[dict]:
    """Identifiers as stored: HASHED types replaced by keyed hash + last 4 (the full number never leaves the case)."""
    k: dict = {}
    rows = []
    for (t, v), x in idents.items():
        rows.append({"type": t, "key": store.ident_key(scon, t, v, k),
                     "display": store.masked(t, v) if t in store.HASHED else (x["display"] or v)[:200],
                     "last4": v[-4:] if t in store.HASHED else None, "items": x["items"],
                     "first_seen": x["first_seen"], "last_seen": x["last_seen"], "custodians": x["custodians"]})
    return rows


# ================================================================================================ register / index
def _case_audit(case_audit, action: str, actor, target, detail):
    if case_audit is not None:
        try:
            case_audit(action, actor, target, detail)
        except Exception:  # noqa: BLE001 - the store audit is still written
            pass


def index_case(con, ident: dict, actor: str | None, case_audit=None, trigger: str = "manual") -> dict:
    """(Re-)write the case's identifiers to the store. Caller has checked that the case is shared."""
    scon = store.connect()
    try:
        idents = case_identifiers(con, include_ip=store.settings(scon)["index_ip"])
        rows = store_rows(scon, idents)
        with store.tx(scon):
            store.upsert_case(scon, ident)
            r = store.case_row(scon, ident["case_key"])
            first = r["registered_at"] is None
            if r["share"] is None:
                scon.execute("UPDATE cases SET share=1, share_set_by=?, share_set_at=? WHERE case_key=?",
                             ("default (full edition)", time.time(), ident["case_key"]))
            n = store.replace_idents(scon, ident["case_key"], rows)
            per: dict[str, int] = {}
            for x in rows:
                per[x["type"]] = per.get(x["type"], 0) + 1
            detail = {"case_key": ident["case_key"], "case_name": ident["name"], "identifiers": n, "by_type": per,
                      "trigger": trigger, "hashed_types": sorted(store.HASHED)}
            store.audit(scon, "intel.register" if first else "intel.index", actor, ident["name"], detail)
    finally:
        scon.close()
    _case_audit(case_audit, "intel.register" if first else "intel.index", actor, "intel", detail)
    return detail


def set_share(con, ident: dict, share: bool, actor: str | None, case_audit=None) -> dict:
    """Explicit opt-in / opt-out. Opt-out deletes every identifier of the case from the store at once."""
    scon = store.connect()
    try:
        with store.tx(scon):
            store.upsert_case(scon, ident)
            scon.execute("UPDATE cases SET share=?, share_set_by=?, share_set_at=? WHERE case_key=?",
                         (1 if share else 0, actor or "examiner", time.time(), ident["case_key"]))
            removed = 0 if share else store.remove_idents(scon, ident["case_key"])
            detail = {"case_key": ident["case_key"], "case_name": ident["name"], "share": share,
                      "identifiers_removed": removed}
            store.audit(scon, "intel.share" if share else "intel.unregister", actor, ident["name"], detail)
    finally:
        scon.close()
    _case_audit(case_audit, "intel.share" if share else "intel.unregister", actor, "intel", detail)
    res = {"share": share, "identifiers_removed": removed}
    if share:
        res["index"] = index_case(con, ident, actor, case_audit)
    return res


# ================================================================================================ matching
def _openable(path: str | None) -> bool:
    return bool(path) and os.path.exists(os.path.join(path, "case.db"))


def _api_id(st, path: str | None) -> str | None:
    """API id under which this server can address the case folder (None: open it first via POST /cases/open)."""
    if st is None or not path:
        return None
    try:
        p = os.path.abspath(path)
        if os.path.normcase(os.path.dirname(p)) == os.path.normcase(st.workspace) and p.endswith(".case"):
            return os.path.basename(p)[:-5]
        return next((k for k, v in st.registered.items() if os.path.normcase(v) == os.path.normcase(p)), None)
    except Exception:  # noqa: BLE001
        return None


def _other(r, openable: bool, st=None) -> dict:
    o = {"case_key": r["case_key"], "name": r["case_name"], "registered_at": iso(r["registered_at"]),
         "openable": openable}
    if openable:
        o.update({"case_id": _api_id(st, r["path"]), "path": r["path"], "case_created": iso(r["case_created"]),
                  "items": r["items"], "first_seen": iso(r["first_seen"]), "last_seen": iso(r["last_seen"]),
                  "custodians": json.loads(r["custodians"] or "[]")})
    return o


def cross_case(con, ident: dict, st=None, idents: dict | None = None) -> dict:
    """Identifiers of this case that also occur in other shared cases (live; stores nothing)."""
    if not os.path.exists(store.store_path()):
        return {"hits": [], "cases": [], "identifiers": 0, "note": LOOKUP_NOTE}
    scon = store.connect()
    try:
        idents = idents if idents is not None else case_identifiers(con, include_ip=store.settings(scon)["index_ip"])
        k: dict = {}
        keyed = {(t, store.ident_key(scon, t, v, k)): x for (t, v), x in idents.items()}
        fam = store.family(scon, ident["case_key"], ident.get("origin_key"))
        found = store.lookup(scon, list(keyed), fam)
    finally:
        scon.close()
    hits, cases = [], {}
    opencache: dict[str, bool] = {}
    for (t, key), rows in found.items():
        x = keyed[(t, key)]
        others = []
        for r in rows:
            ok = opencache.setdefault(r["case_key"], _openable(r["path"]))
            others.append(_other(r, ok, st))
            c = cases.setdefault(r["case_key"], {"case_key": r["case_key"], "name": r["case_name"], "openable": ok,
                                                 "identifiers": 0, **({"case_id": others[-1].get("case_id"),
                                                                       "path": r["path"]} if ok else {})})
            c["identifiers"] += 1
        hits.append({"type": t, "label": store.TYPES.get(t, t), "entity_id": x.get("entity_id"),
                     "value": store.masked(t, x["value"]) if t in store.HASHED else x["display"],
                     "items": x["items"], "first_seen": iso(x["first_seen"]), "last_seen": iso(x["last_seen"]),
                     "other_cases": others})
    hits.sort(key=lambda h: (-len(h["other_cases"]), h["type"], h["value"]))
    return {"hits": hits, "cases": sorted(cases.values(), key=lambda c: -c["identifiers"]),
            "identifiers": len(idents), "note": LOOKUP_NOTE}


def _summary(res: dict) -> dict:
    return {"identifiers": res["identifiers"], "seen_elsewhere": len(res["hits"]),
            "other_cases": [{"case_key": c["case_key"], "name": c["name"], "identifiers": c["identifiers"]}
                            for c in res["cases"][:50]],
            "sample": [{"type": h["type"], "value": h["value"], "cases": len(h["other_cases"])}
                       for h in res["hits"][:50]]}


def run_match(con, ident: dict, actor: str | None, trigger: str, case_audit=None, st=None) -> dict:
    """Cross-case match for one case, audited (store + case)."""
    res = cross_case(con, ident, st)
    summ = {"trigger": trigger, **_summary(res)}
    if os.path.exists(store.store_path()):
        scon = store.connect()
        try:
            with store.tx(scon):
                store.upsert_case(scon, ident)
                store.audit(scon, "intel.match", actor, ident["name"], {"case_key": ident["case_key"], **summ})
        finally:
            scon.close()
    _case_audit(case_audit, "intel.match", actor, "intel", summ)
    return res


# ================================================================================================ global search
def _candidates(q: str) -> list[tuple[str, str]]:
    """Plausible (type, normalised value) readings of a search string."""
    from analyser.extract import pii_in
    from analyser.extract.entities import _luhn, norm_phone, valid_iban
    s = q.strip()
    out: list[tuple[str, str]] = []
    if not s:
        return out
    low = s.lower()
    digits = re.sub(r"\D", "", s)
    compact = re.sub(r"[\s-]", "", s)
    if "@" in s:
        out += [("email", low), ("upi", low)]
    p = norm_phone(s)
    if p:
        out.append(("phone", p))
    if s.startswith("+") and 8 <= len(digits) <= 15:
        out.append(("phone", "+" + digits))
    if compact.isdigit():
        if 13 <= len(digits) <= 19 and _luhn(digits):
            out.append(("card", digits))
        if len(digits) == 12 and pii_in.verhoeff_valid(digits):
            out.append(("aadhaar", digits))
        if len(digits) == 16 and pii_in.verhoeff_valid(digits):
            out.append(("aadhaar_vid", digits))
        if len(digits) in (14, 15):
            out.append(("imei", digits))
        if len(digits) == 10:
            out.append(("phone", "+91" + digits))
    iban = valid_iban(s)
    if iban:
        out.append(("iban", iban))
    if re.fullmatch(r"0x[0-9a-fA-F]{40}", s):
        out.append(("eth", low))
    if re.fullmatch(r"[13][1-9A-HJ-NP-Za-km-z]{25,34}", s):
        out.append(("btc", s))
    if re.fullmatch(r"bc1[0-9a-zA-Z]{11,71}", s, re.I):
        out.append(("btc", low))
    up = compact.upper()
    if re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", up):
        out.append(("pan", up))
    if re.fullmatch(r"[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,4}|\d{2}BH\d{4}[A-Z]{1,2}", up):
        out.append(("vehicle", up))
    out += [("device_serial", low), ("usb_serial", _norm_serial(s))]
    try:
        ipaddress.ip_address(s)
        out.append(("ip", s))
    except ValueError:
        pass
    return list(dict.fromkeys(out))


def mask_query(q: str) -> str:
    """Audit form of a search: long digit runs (card / Aadhaar / account numbers) reduced to their last 4 digits."""
    def m(x):
        d = re.sub(r"\D", "", x.group(0))
        phone = x.start() > 0 and q[x.start() - 1] == "+"
        return f"[{len(d)} digits …{d[-4:]}]" if len(d) >= 12 and not phone else x.group(0)
    return re.sub(r"\d[\d \-]{10,}\d", m, q)


def search(q: str, st=None, actor: str | None = None, case_ctx: dict | None = None, case_audit=None,
           limit: int = 200) -> dict:
    """Where else have we seen <q>? Exact match on every plausible reading (hashed types via keyed hash); partial
    match (substring, >= 4 characters) on non-hashed identifiers; a 4-digit query also matches the last 4 digits of
    hashed card / Aadhaar entries."""
    q = (q or "").strip()[:200]
    if len(q) < 3:
        raise HTTPException(400, "Enter at least 3 characters")
    scon = store.connect()
    try:
        k: dict = {}
        exact = [(t, store.ident_key(scon, t, v, k)) for t, v in _candidates(q)]
        rows: list = []
        seen = set()
        base = ("SELECT i.*, c.name AS case_name, c.case_id, c.path, c.created_at AS case_created, c.registered_at "
                "FROM idents i JOIN cases c ON c.case_key = i.case_key WHERE c.share = 1 AND ")
        for t, key in exact:
            for r in scon.execute(base + "i.type = ? AND i.key = ?", (t, key)):
                rows.append((r, "exact"))
                seen.add((r["case_key"], r["type"], r["key"]))
        partial = []
        if len(q) >= 4:
            like = "%" + q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            digits = re.sub(r"\D", "", q)
            qs = [like]
            extra = ""
            if len(digits) >= 4 and digits != q:
                qs.append("%" + digits + "%")
                extra = " OR lower(i.key) LIKE ? ESCAPE '\\'"
            partial = scon.execute(base + f"i.type NOT IN ('card','aadhaar','aadhaar_vid') AND "
                                          f"(lower(i.key) LIKE ? ESCAPE '\\'{extra} OR lower(i.display) LIKE ? "
                                          f"ESCAPE '\\') LIMIT ?", (*qs, like, limit)).fetchall()
            if re.fullmatch(r"\d{4}", q):
                partial += scon.execute(base + "i.type IN ('card','aadhaar','aadhaar_vid') AND i.last4 = ? LIMIT ?",
                                        (q, limit)).fetchall()
        for r in partial:
            if (r["case_key"], r["type"], r["key"]) not in seen:
                seen.add((r["case_key"], r["type"], r["key"]))
                rows.append((r, "last4" if r["type"] in store.HASHED else "partial"))
        groups: dict[tuple[str, str], dict] = {}
        opencache: dict[str, bool] = {}
        for r, how in rows[:limit]:
            g = groups.setdefault((r["type"], r["key"]), {"type": r["type"], "label": store.TYPES.get(r["type"]),
                                                          "value": r["display"], "match": how, "cases": []})
            ok = opencache.setdefault(r["case_key"], _openable(r["path"]))
            o = _other(r, ok, st)
            if case_ctx and r["case_key"] in case_ctx.get("family", ()):
                o["this_case"] = True
            g["cases"].append(o)
        res = {"q": q, "results": sorted(groups.values(), key=lambda g: (g["match"] != "exact", -len(g["cases"]))),
               "cases_registered": scon.execute("SELECT COUNT(*) FROM cases WHERE share=1").fetchone()[0]}
        detail = {"q": mask_query(q), "q_sha256": hashlib.sha256(q.encode("utf-8")).hexdigest(), "q_length": len(q),
                  "readings": sorted({t for t, _ in exact}), "results": len(res["results"]),
                  "cases": sorted({c["name"] for g in res["results"] for c in g["cases"]})[:50]}
        with store.tx(scon):
            store.audit(scon, "intel.search", actor, case_ctx.get("name") if case_ctx else None, detail)
    finally:
        scon.close()
    _case_audit(case_audit, "intel.search", actor, "intel", {"q": mask_query(q), "results": len(res["results"])})
    return res


# ================================================================================================ hooks / insights
def on_ingest_finalise(case, actor):
    """Index the case when it is shared (default ON in the full edition), then match against other cases."""
    ident = case_ident(case.db, case.path, case.id)
    scon = store.connect()
    try:
        state = share_state(scon, ident)
    finally:
        scon.close()

    def ca(action, a, target, detail):
        case.audit(action, actor=a, target=target, detail=detail)

    out = {"shared": state["shared"]}
    if state["shared"]:
        out["indexed"] = index_case(case.db, ident, actor, ca, trigger="after_ingest")["identifiers"]
    res = run_match(case.db, ident, actor, "after_ingest", ca)
    out["seen_in_other_cases"] = len(res["hits"])
    out["other_cases"] = len(res["cases"])
    return out


def intel_insights(con, add, path: str | None = None):
    """Overview insights: identifiers seen in other cases, watch-list hits. ``con`` = any case connection."""
    if not os.path.exists(store.store_path()):
        return
    ident = case_ident(con, path or "")
    res = cross_case(con, ident)
    for h in res["hits"][:3]:
        names = [o["name"] for o in h["other_cases"]]
        n = len(names)
        add("warn", f"This {h['label'].lower()} appears in {n} other case{'s' if n != 1 else ''}: "
                    f"{', '.join(names[:3])}{' …' if n > 3 else ''}",
            f"{h['value']} — {h['items']} item{'s' if h['items'] != 1 else ''} in this case. "
            f"Cross-case index of this workstation (derived; same identifier, not necessarily the same person).",
            {"view": "intel", "params": {}})
    if len(res["hits"]) > 3:
        add("info", f"{len(res['hits'])} identifiers of this case were also seen in other cases",
            f"Across {len(res['cases'])} other case(s) registered on this workstation.", {"view": "intel", "params": {}})
    try:
        from .watchlists import case_hit_summary
        for s in case_hit_summary(ident["case_key"])[:5]:
            add("alert" if s["priority"] == "high" else "warn",
                f"Watch list '{s['list_name']}': {s['entries']} entr{'ies' if s['entries'] != 1 else 'y'} matched",
                f"{', '.join(s['matched'][:4])}{' …' if len(s['matched']) > 4 else ''} — {s['items']} item(s). "
                f"Last matched {s['last_at']}.", {"view": "watchlists", "params": {}})
    except Exception:  # noqa: BLE001 - optional
        pass


# ================================================================================================ routes
def _ctx(request: Request, c: str):
    st = state_of(request)
    path = st.case_path(c)
    with st.ro(c) as case:
        ident = case_ident(case.db, path, c)
    return st, path, ident


def _case_auditor(st, path):
    def f(action, actor, target, detail):
        st.audit(path, action, actor, target, detail)
    return f


@router.get("/intel/settings")
def get_settings():
    scon = store.connect()
    try:
        s = store.settings(scon)
        s["cases_shared"] = scon.execute("SELECT COUNT(*) FROM cases WHERE share=1").fetchone()[0]
        s["identifiers"] = scon.execute("SELECT COUNT(*) FROM idents").fetchone()[0]
        s["hashed_types"] = sorted(store.HASHED)
        s["types"] = store.TYPES
        return s
    finally:
        scon.close()


@router.put("/intel/settings")
def put_settings(request: Request, body: dict = Body(...)):
    scon = store.connect()
    try:
        with store.tx(scon):
            if "index_ip" in body:
                store.set_meta(scon, "index_ip", "1" if body["index_ip"] else "0")
                if not body["index_ip"]:
                    scon.execute("DELETE FROM idents WHERE type='ip'")
            store.audit(scon, "intel.settings", actor_of(request), None, {k: body[k] for k in ("index_ip",) if k in body})
        return store.settings(scon)
    finally:
        scon.close()


@router.get("/intel/cases")
def list_registered(request: Request):
    st = state_of(request)
    scon = store.connect()
    try:
        rows = scon.execute("SELECT * FROM cases ORDER BY created_at DESC").fetchall()
    finally:
        scon.close()
    out = []
    for r in rows:
        ok = _openable(r["path"])
        d = {"case_key": r["case_key"], "name": r["name"], "shared": bool(r["share"]),
             "registered_at": iso(r["registered_at"]), "indexed_at": iso(r["indexed_at"]),
             "identifiers": r["identifiers"], "openable": ok, "read_only": bool(r["read_only"]),
             "portable": bool(r["portable"]), "share_set_by": r["share_set_by"], "share_set_at": iso(r["share_set_at"])}
        if ok:
            d["path"] = r["path"]
            d["case_id"] = _api_id(st, r["path"])
        out.append(d)
    return out


@router.get("/intel/cases/{c}/status")
def case_status(c: str, request: Request):
    st, path, ident = _ctx(request, c)
    scon = store.connect()
    try:
        s = share_state(scon, ident)
        s["store"] = store.settings(scon)
    finally:
        scon.close()
    s["case_name"] = ident["name"]
    return s


@router.post("/intel/cases/{c}/share")
def case_share(c: str, request: Request, body: dict = Body(...)):
    """{share: bool} - register (index now) or unregister (delete this case's identifiers from the store)."""
    if not isinstance(body, dict) or not isinstance(body.get("share"), bool):
        raise HTTPException(400, "share must be true or false")
    st, path, ident = _ctx(request, c)
    actor = actor_of(request)
    if not ident["read_only"]:
        try:   # the case setting travels with a writable case
            with st.rw(c) as case:
                case.set_info("intel_share", "1" if body["share"] else "0")
        except Exception:  # noqa: BLE001
            pass
    with st.ro(c) as case:
        res = set_share(case.db, ident, body["share"], actor, _case_auditor(st, path))
    return res


@router.post("/intel/cases/{c}/reindex")
def case_reindex(c: str, request: Request):
    st, path, ident = _ctx(request, c)
    scon = store.connect()
    try:
        if not share_state(scon, ident)["shared"]:
            raise HTTPException(409, "This case is not shared with the intelligence index")
    finally:
        scon.close()
    with st.ro(c) as case:
        return index_case(case.db, ident, actor_of(request), _case_auditor(st, path))


@router.post("/intel/cases/{c}/match")
def case_match(c: str, request: Request):
    st, path, ident = _ctx(request, c)
    with st.ro(c) as case:
        res = run_match(case.db, ident, actor_of(request), "manual", _case_auditor(st, path), st)
    return res


@router.get("/intel/cases/{c}/hits")
def case_hits(c: str, request: Request):
    st, path, ident = _ctx(request, c)
    with st.ro(c) as case:
        return cross_case(case.db, ident, st)


@router.get("/intel/cases/{c}/seen")
def case_seen(c: str, request: Request):
    """Compact map for entity chips: entity_id -> number of other cases."""
    st, path, ident = _ctx(request, c)
    with st.ro(c) as case:
        res = cross_case(case.db, ident, st)
    return {"entities": {str(h["entity_id"]): len(h["other_cases"]) for h in res["hits"] if h["entity_id"]},
            "values": [{"type": h["type"], "value": h["value"], "cases": len(h["other_cases"])} for h in res["hits"]]}


@router.get("/intel/search")
def global_search(request: Request, q: str = "", c: str | None = None):
    st = state_of(request)
    ctx, auditor = None, None
    if c:
        st, path, ident = _ctx(request, c)
        scon = store.connect()
        try:
            fam = store.family(scon, ident["case_key"], ident.get("origin_key"))
        finally:
            scon.close()
        ctx = {"name": ident["name"], "family": fam}
        auditor = _case_auditor(st, path)
    return search(q, st, actor_of(request), ctx, auditor)


@router.get("/intel/audit")
def store_audit(limit: int = 200):
    scon = store.connect()
    try:
        rows = scon.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (min(5000, max(1, limit)),)).fetchall()
    finally:
        scon.close()
    return [{"id": r["id"], "at": iso(r["at"]), "actor": r["actor"], "action": r["action"], "target": r["target"],
             "detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows]
