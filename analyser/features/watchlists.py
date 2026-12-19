"""Watch lists (docs/validation/intel.md): shared lists of persons of interest and identifiers, matched against every
case at ingest finalise and on demand.

Lists live in the workstation store ``<data_dir>/intel.db`` (analyser.features.intel_store): name, category,
priority (high / medium / low), source, reference, description, expiry, optional automation (tag name, finding
folder). Entries: kind + value (+ person, note, priority, expiry).

Entry kinds and how they match a case:

* identifier kinds - phone, email, upi, wallet (BTC / ETH), vehicle, imei, iban, card, aadhaar, pan, serial (device
  / USB), ip: the value is normalised exactly like extracted entities (phones to +CC..., IBAN without spaces, ...)
  and compared with the case's identifiers (entities + device artifacts). Card / Aadhaar entries are stored as a
  keyed hash + last 4 (never in full) and compared by hash.
* name / alias: a person entity with the same name (case-insensitive), or the name as a phrase in the full-text
  index (same engine as search).
* keyword: phrase in the full-text index.
* regex: Python regular expression (validated on entry, max 300 chars) applied to extracted identifiers, item names
  and indexed text (first 2 MB per item; a run stops scanning text after 60 s and reports 'partial').

Every run is recorded (wl_runs) and every hit upserted (wl_hits: first / last matched); runs are audited in the store
and in the case audit trail ('watchlist.match', with every hit). When a list names a tag or a finding folder, the
matched items are tagged / bookmarked through analyser.features.automation (idempotent; skipped for read-only cases).
Item data is never modified.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import time
import uuid

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, parse_time

from . import intel_store as store

router = APIRouter()

PRIORITIES = ("high", "medium", "low")
CATEGORIES = ("Person of interest", "Wanted", "Missing person", "Fraud", "Narcotics", "Terrorism", "Cyber",
              "Vehicle", "Other")
KINDS: dict[str, tuple[str, tuple[str, ...]]] = {
    # kind -> (label, identifier types it matches)
    "name": ("Name", ()), "alias": ("Alias", ()),
    "phone": ("Phone", ("phone",)), "email": ("Email", ("email",)), "upi": ("UPI ID", ("upi",)),
    "wallet": ("Crypto wallet", ("btc", "eth")), "vehicle": ("Vehicle", ("vehicle",)), "imei": ("IMEI", ("imei",)),
    "iban": ("IBAN", ("iban",)), "card": ("Card number", ("card",)), "aadhaar": ("Aadhaar", ("aadhaar", "aadhaar_vid")),
    "pan": ("PAN", ("pan",)), "serial": ("Device / USB serial", ("device_serial", "usb_serial")),
    "ip": ("IP address", ("ip",)),
    "remote_id": ("Remote-access ID (AnyDesk, TeamViewer ...)", ("remote_id",)),
    "keyword": ("Keyword", ()), "regex": ("Regular expression", ()),
}
HASHED_KINDS = {"card", "aadhaar"}
REGEX_MAX = 300
TEXT_CAP = 2_000_000
TEXT_BUDGET_S = 60.0
REGEX_MAX_VALUES = 20                 # more distinct matched strings per entry -> one summarised hit
CSV_COLUMNS = ["kind", "value", "person", "note", "priority", "expires"]


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


# ================================================================================================ normalisation
def normalise(kind: str, value: str) -> tuple[str, str, str | None, str]:
    """(match value, display, last4, identifier type) for an entry; raises ValueError when it is not valid."""
    from analyser.extract import pii_in
    from analyser.extract.entities import _luhn, norm_phone, valid_iban
    v = (value or "").strip()
    if not v:
        raise ValueError("Value is empty")
    if len(v) > 500:
        raise ValueError("Value is too long (max 500 characters)")
    digits = re.sub(r"\D", "", v)
    if kind in ("name", "alias", "keyword"):
        return v.casefold(), v, None, ""
    if kind == "regex":
        if len(v) > REGEX_MAX:
            raise ValueError(f"Regular expression too long (max {REGEX_MAX} characters)")
        try:
            re.compile(v)
        except re.error as e:
            raise ValueError(f"Invalid regular expression: {e}")
        return v, v, None, ""
    if kind == "phone":
        p = norm_phone(v) or (("+" + digits) if v.startswith("+") and 8 <= len(digits) <= 15 else None)
        if not p and len(digits) == 10:
            p = "+91" + digits
        if not p:
            raise ValueError("Not a phone number")
        return p, v, None, "phone"
    if kind in ("email", "upi"):
        if "@" not in v:
            raise ValueError(f"Not a{'n email address' if kind == 'email' else ' UPI ID'}")
        return v.lower(), v, None, kind
    if kind == "wallet":
        if re.fullmatch(r"0x[0-9a-fA-F]{40}", v):
            return v.lower(), v, None, "eth"
        if re.fullmatch(r"bc1[0-9a-zA-Z]{11,71}", v, re.I):
            return v.lower(), v, None, "btc"
        if re.fullmatch(r"[13][1-9A-HJ-NP-Za-km-z]{25,34}", v):
            return v, v, None, "btc"
        raise ValueError("Not a Bitcoin or Ethereum address")
    if kind == "vehicle":
        return re.sub(r"[\s-]", "", v).upper(), v, None, "vehicle"
    if kind == "imei":
        if len(digits) not in (14, 15):
            raise ValueError("IMEI must have 15 digits")
        return digits, digits, None, "imei"
    if kind == "iban":
        iban = valid_iban(v)
        if not iban:
            raise ValueError("Not a valid IBAN (checksum)")
        return iban, v, None, "iban"
    if kind == "card":
        if not (13 <= len(digits) <= 19 and _luhn(digits)):
            raise ValueError("Not a valid card number (Luhn)")
        return digits, store.masked("card", digits), digits[-4:], "card"
    if kind == "aadhaar":
        if len(digits) == 12 and pii_in.verhoeff_valid(digits):
            return digits, store.masked("aadhaar", digits), digits[-4:], "aadhaar"
        if len(digits) == 16 and pii_in.verhoeff_valid(digits):
            return digits, store.masked("aadhaar_vid", digits), digits[-4:], "aadhaar_vid"
        raise ValueError("Not a valid Aadhaar number / VID (Verhoeff)")
    if kind == "pan":
        up = re.sub(r"\s", "", v).upper()
        if not re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", up):
            raise ValueError("PAN must look like AAAAA9999A")
        return up, up, None, "pan"
    if kind == "serial":
        return v.lower(), v, None, "serial"
    if kind == "remote_id":      # AnyDesk "123 456 789" = "123456789"; aliases (name@ad) lower-cased
        rid = re.sub(r"[\s-]", "", v).lower()
        if len(rid) < 4:
            raise ValueError("Remote-access ID too short")
        return rid, v, None, "remote_id"
    if kind == "ip":
        import ipaddress
        try:
            ipaddress.ip_address(v)
        except ValueError:
            raise ValueError("Not an IP address")
        return v, v, None, "ip"
    raise ValueError(f"Unknown kind: {kind}")


def _entry_key(scon, kind: str, value: str) -> tuple[str, str, str | None]:
    """(stored key, stored display value, last4). HASHED kinds keep only a keyed hash + last 4."""
    norm, disp, last4, typ = normalise(kind, value)
    if kind in HASHED_KINDS:
        return store.ident_key(scon, typ, norm), disp, last4
    return norm, (disp if kind in ("name", "alias", "keyword", "regex") else disp)[:500], last4


# ================================================================================================ store access
def _list_out(r, counts: dict | None = None) -> dict:
    d = {k: r[k] for k in ("uid", "name", "category", "priority", "source", "reference", "description",
                           "tag_name", "folder_name", "significance", "created_by", "updated_by")}
    d.update({"active": bool(r["active"]), "expires_at": iso(r["expires_at"]), "created_at": iso(r["created_at"]),
              "updated_at": iso(r["updated_at"]),
              "expired": bool(r["expires_at"] and r["expires_at"] < time.time())})
    if counts is not None:
        d.update(counts.get(r["uid"], {"entries": 0, "hits": 0, "cases": 0}))
    return d


def _entry_out(r) -> dict:
    return {"id": r["id"], "list_uid": r["list_uid"], "kind": r["kind"], "kind_label": KINDS.get(r["kind"], (r["kind"],))[0],
            "value": r["value"], "hashed": r["kind"] in HASHED_KINDS, "person": r["person"], "note": r["note"],
            "priority": r["priority"], "expires_at": iso(r["expires_at"]), "active": bool(r["active"]),
            "expired": bool(r["expires_at"] and r["expires_at"] < time.time()),
            "created_at": iso(r["created_at"]), "created_by": r["created_by"]}


def _get_list(scon, uid: str):
    r = scon.execute("SELECT * FROM watchlists WHERE uid=?", (uid,)).fetchone()
    if r is None:
        _bad(f"Watch list not found: {uid}", 404)
    return r


def _time(v, name: str):
    if v in (None, ""):
        return None
    t = parse_time(v, end_of_period=True)
    if t is None:
        _bad(f"Invalid date for {name}: {v!r}")
    return t


def _list_fields(body: dict, partial: bool) -> dict:
    f: dict = {}
    if "name" in body or not partial:
        name = str(body.get("name") or "").strip()
        if not name:
            _bad("Name is required")
        f["name"] = name[:200]
    for k in ("category", "source", "reference", "description", "tag_name", "folder_name"):
        if k in body:
            f[k] = (str(body[k]).strip()[:2000] or None) if body[k] is not None else None
    if "priority" in body or not partial:
        p = body.get("priority") or "medium"
        if p not in PRIORITIES:
            _bad(f"priority must be one of {', '.join(PRIORITIES)}")
        f["priority"] = p
    if "significance" in body:
        s = body["significance"] or None
        if s not in (None, "key", "supporting", "review"):
            _bad("significance must be key, supporting or review")
        f["significance"] = s
    if "active" in body:
        f["active"] = 1 if body["active"] else 0
    if "expires_at" in body:
        f["expires_at"] = _time(body["expires_at"], "expires_at")
    return f


def add_entries(scon, uid: str, entries: list[dict], actor: str | None, source: str = "manual") -> dict:
    """Validate + insert entries (caller holds a store transaction). Returns {added, duplicates, invalid[...]}."""
    have = {(r[0], r[1]) for r in scon.execute("SELECT kind, key FROM wl_entries WHERE list_uid=?", (uid,))}
    added, dup, invalid = [], 0, []
    now = time.time()
    for n, e in enumerate(entries, 1):
        kind = str(e.get("kind") or "").strip().lower()
        try:
            if kind not in KINDS:
                raise ValueError(f"Unknown kind {kind!r} (use one of: {', '.join(KINDS)})")
            key, disp, last4 = _entry_key(scon, kind, str(e.get("value") or ""))
            pr = e.get("priority") or None
            if pr not in (None, *PRIORITIES):
                raise ValueError(f"priority must be one of {', '.join(PRIORITIES)}")
            exp = e.get("expires_at", e.get("expires"))
            exp = parse_time(exp, end_of_period=True) if exp not in (None, "") else None
            if e.get("expires_at", e.get("expires")) not in (None, "") and exp is None:
                raise ValueError("Invalid expiry date")
        except ValueError as ex:
            invalid.append({"row": e.get("_row", n), "kind": kind, "error": str(ex)})
            continue
        if (kind, key) in have:
            dup += 1
            continue
        have.add((kind, key))
        rid = scon.execute(
            "INSERT INTO wl_entries(list_uid, kind, value, key, last4, person, note, priority, expires_at, active, "
            "created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,1,?,?)",
            (uid, kind, disp, key, last4, (str(e.get("person") or "").strip()[:200] or None),
             (str(e.get("note") or "").strip()[:2000] or None), pr, exp, now, actor)).lastrowid
        added.append(rid)
    scon.execute("UPDATE watchlists SET updated_at=?, updated_by=? WHERE uid=?", (now, actor, uid))
    detail = {"list_uid": uid, "added": len(added), "duplicates": dup, "invalid": len(invalid), "source": source,
              "entry_ids": added[:1000]}
    store.audit(scon, "watchlist.entries.add", actor, uid, detail)
    return {"added": len(added), "entry_ids": added, "duplicates": dup, "invalid": invalid[:200],
            "invalid_count": len(invalid)}


def parse_csv(text: str) -> list[dict]:
    """CSV with header kind,value[,person,note,priority,expires] (delimiter sniffed: , ; TAB)."""
    text = text.lstrip("\ufeff")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rd = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not rd.fieldnames or not {"kind", "value"} <= {(f or "").strip().lower() for f in rd.fieldnames}:
        raise ValueError("CSV needs a header row with at least the columns kind and value")
    out = []
    for n, row in enumerate(rd, 2):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
        if not any(r.values()):
            continue
        r["_row"] = n
        out.append(r)
    return out


def export_csv(scon, uid: str) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS + ["hashed"])
    for r in scon.execute("SELECT * FROM wl_entries WHERE list_uid=? ORDER BY id", (uid,)):
        w.writerow([r["kind"], r["value"], r["person"] or "", r["note"] or "", r["priority"] or "",
                    (iso(r["expires_at"]) or "")[:10], "yes" if r["kind"] in HASHED_KINDS else ""])
    return buf.getvalue()


# ================================================================================================ matching
def _live_entries(scon) -> list[dict]:
    now = time.time()
    rows = scon.execute(
        "SELECT e.*, w.name AS list_name, w.priority AS list_priority, w.category, w.tag_name, w.folder_name, "
        "w.significance FROM wl_entries e JOIN watchlists w ON w.uid = e.list_uid WHERE w.active = 1 AND e.active = 1 "
        "AND (w.expires_at IS NULL OR w.expires_at >= ?) AND (e.expires_at IS NULL OR e.expires_at >= ?) "
        "ORDER BY e.id", (now, now)).fetchall()
    return [dict(r) for r in rows]


def _fts_ids(con, phrase: str) -> list[int]:
    from analyser.api.search import matching_ids
    p = phrase.replace('"', " ").strip()
    if not p:
        return []
    try:
        return matching_ids(con, {"q": f'"{p}"'})
    except Exception:  # noqa: BLE001 - an unparsable phrase matches nothing
        try:
            con.execute("DROP TABLE IF EXISTS temp._m")
        except Exception:  # noqa: BLE001
            pass
        return []


def match_case(con, ident: dict, actor: str | None, trigger: str, case_audit=None, apply_actions: bool = False,
               list_uids: list[str] | None = None) -> dict:
    """Match every live watch-list entry against one case. ``con``: case connection (read-write when
    apply_actions). Records the run + hits in the store, audits store and case. Returns a summary with hits."""
    from .intel import case_identifiers
    t0 = time.time()
    scon = store.connect()
    try:
        entries = [e for e in _live_entries(scon) if not list_uids or e["list_uid"] in list_uids]
        if not entries:
            return {"entries": 0, "hits": [], "partial": False, "trigger": trigger}
        idents = case_identifiers(con, include_ip=True, item_ids=True)
        k: dict = {}
        by_key: dict[tuple[str, str], dict] = {}
        for (t, v), x in idents.items():
            by_key[(t, store.ident_key(scon, t, v, k) if t in store.HASHED else v)] = x
        persons = {}
        try:
            for eid, v in con.execute("SELECT id, value FROM entities WHERE type='person'"):
                persons.setdefault(v.casefold(), []).append(eid)
        except Exception:  # noqa: BLE001
            pass
        hits: list[dict] = []
        partial = False
        regexes = [e for e in entries if e["kind"] == "regex"]
        for e in entries:
            kind = e["kind"]
            found: list[tuple[str, list[int]]] = []
            if kind in HASHED_KINDS:
                for t in KINDS[kind][1]:
                    x = by_key.get((t, e["key"]))
                    if x:
                        found.append((store.masked(t, x["value"]), x.get("item_ids") or []))
            elif KINDS[kind][1]:
                for t in KINDS[kind][1]:
                    x = by_key.get((t, e["key"]))
                    if x:
                        found.append((x["display"], x.get("item_ids") or []))
            elif kind in ("name", "alias"):
                ids: set[int] = set()
                for eid in persons.get(e["key"], []):
                    ids.update(r[0] for r in con.execute("SELECT item_id FROM entity_hits WHERE entity_id=?", (eid,)))
                ids.update(_fts_ids(con, e["value"]))
                if ids:
                    found.append((e["value"], sorted(ids)))
            elif kind == "keyword":
                ids2 = _fts_ids(con, e["value"])
                if ids2:
                    found.append((e["value"], ids2))
            for disp, ids in found:
                hits.append({"entry": e, "matched": disp, "item_ids": sorted(set(ids))})
        if regexes:
            rhits, partial = _regex_scan(con, regexes, idents, t0)
            hits += rhits
        now = time.time()
        with store.tx(scon):
            store.upsert_case(scon, ident)
            run_id = scon.execute(
                "INSERT INTO wl_runs(case_key, case_name, at, trigger, actor, entries, hits, detail) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (ident["case_key"], ident["name"], now, trigger, actor, len(entries), len(hits),
                 json.dumps({"partial": partial, "secs": round(now - t0, 2)}))).lastrowid
            new = 0
            for h in hits:
                e = h["entry"]
                r = scon.execute("SELECT id FROM wl_hits WHERE entry_id=? AND case_key=? AND matched=?",
                                 (e["id"], ident["case_key"], h["matched"])).fetchone()
                if r is None:
                    new += 1
                    scon.execute(
                        "INSERT INTO wl_hits(run_id, list_uid, entry_id, case_key, case_name, kind, matched, items, "
                        "item_ids, first_at, last_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (run_id, e["list_uid"], e["id"], ident["case_key"], ident["name"], e["kind"], h["matched"],
                         len(h["item_ids"]), json.dumps(h["item_ids"][:200]), now, now))
                else:
                    scon.execute("UPDATE wl_hits SET run_id=?, items=?, item_ids=?, last_at=?, case_name=? WHERE id=?",
                                 (run_id, len(h["item_ids"]), json.dumps(h["item_ids"][:200]), now, ident["name"],
                                  r[0]))
                h["new"] = r is None
            detail = {"case_key": ident["case_key"], "run_id": run_id, "trigger": trigger, "entries": len(entries),
                      "hits": len(hits), "new_hits": new, "partial": partial,
                      "matches": [_hit_audit(h) for h in hits[:500]]}
            store.audit(scon, "watchlist.match", actor, ident["name"], detail)
    finally:
        scon.close()
    case_detail = {k2: v for k2, v in detail.items() if k2 != "case_key"}
    actions = []
    if apply_actions and hits:
        actions = _apply_actions(con, hits, actor, trigger)
        case_detail["actions"] = actions
    if case_audit is not None:
        try:
            case_audit("watchlist.match", actor, "watchlists", case_detail)
        except Exception:  # noqa: BLE001
            pass
    return {"run_id": run_id, "entries": len(entries), "trigger": trigger, "partial": partial, "new_hits": new,
            "actions": actions, "hits": [_hit_out(h) for h in hits]}


def _hit_audit(h: dict) -> dict:
    e = h["entry"]
    return {"list_uid": e["list_uid"], "list": e["list_name"], "entry_id": e["id"], "kind": e["kind"],
            "matched": h["matched"], "items": len(h["item_ids"]), "item_ids": h["item_ids"][:20]}


def _hit_out(h: dict) -> dict:
    e = h["entry"]
    return {"list_uid": e["list_uid"], "list_name": e["list_name"], "priority": e["priority"] or e["list_priority"],
            "category": e["category"], "entry_id": e["id"], "kind": e["kind"], "entry_value": e["value"],
            "person": e["person"], "matched": h["matched"], "items": len(h["item_ids"]),
            "item_ids": h["item_ids"][:200], "new": h.get("new", False)}


def _regex_scan(con, regexes: list[dict], idents: dict, t0: float) -> tuple[list[dict], bool]:
    comp = []
    for e in regexes:
        try:
            comp.append((e, re.compile(e["key"], re.I)))
        except re.error:
            continue
    found: dict[int, dict[str, set]] = {e["id"]: {} for e, _ in comp}

    def note(e, disp, iid):
        found[e["id"]].setdefault(disp[:200], set()).add(iid)

    for (t, v), x in idents.items():          # identifiers (hashed types never shown in full)
        for e, rx in comp:
            if rx.search(v) or rx.search(x["display"] or ""):
                disp = store.masked(t, v) if t in store.HASHED else x["display"]
                for iid in x.get("item_ids") or []:
                    note(e, disp, iid)
    for iid, name in con.execute("SELECT id, name FROM items WHERE is_dir=0"):
        for e, rx in comp:
            m = rx.search(name or "")
            if m:
                note(e, m.group(0), iid)
    partial = False
    try:
        cur = con.execute("SELECT rowid, substr(content, 1, ?) FROM fts_items", (TEXT_CAP,))
        for iid, text in cur:
            if time.time() - t0 > TEXT_BUDGET_S:
                partial = True
                break
            if not text:
                continue
            for e, rx in comp:
                m = rx.search(text)
                if m:
                    note(e, m.group(0), iid)
    except Exception:  # noqa: BLE001 - no text index
        pass
    out = []
    for e, _ in comp:
        vals = found[e["id"]]
        if len(vals) > REGEX_MAX_VALUES:      # many distinct strings (e.g. invoice numbers): one summarised hit
            ids_all = sorted(set().union(*vals.values()))
            top = sorted(vals, key=lambda v: -len(vals[v]))[:3]
            out.append({"entry": e, "matched": f"{len(vals)} distinct matches, e.g. {', '.join(top)}"[:200],
                        "item_ids": ids_all})
            continue
        for disp, ids in vals.items():
            out.append({"entry": e, "matched": disp, "item_ids": sorted(ids)})
    return out, partial


def _apply_actions(con, hits: list[dict], actor: str | None, trigger: str) -> list[dict]:
    """Tag / bookmark matched items via the automation module (per list; idempotent)."""
    from . import automation as auto
    by_list: dict[str, dict] = {}
    for h in hits:
        e = h["entry"]
        if not (e.get("tag_name") or e.get("folder_name")):
            continue
        g = by_list.setdefault(e["list_uid"], {"e": e, "ids": set()})
        g["ids"].update(h["item_ids"])
    out = []
    for uid, g in by_list.items():
        e, ids = g["e"], sorted(g["ids"])
        rule = {"id": None, "name": f"Watch list '{e['list_name']}'",
                "condition": {"type": "watchlist", "list_uid": uid}}
        a_actor = f"watchlist:{e['list_name']}"[:120]
        res = {"list_uid": uid, "list": e["list_name"], "items": len(ids)}
        if not con.in_transaction:
            con.execute("BEGIN IMMEDIATE")
        con.execute("SAVEPOINT watchlist_action")
        try:
            if e.get("tag_name"):
                res["tag"] = auto._apply_tag(con, rule, {"type": "tag", "tag_id": None, "tag_name": e["tag_name"]},
                                             ids, a_actor, time.time())
            if e.get("folder_name"):
                res["folder"] = auto._apply_folder(
                    con, rule, {"type": "finding_folder", "folder_name": e["folder_name"],
                                "significance": e.get("significance") or "review"}, ids, a_actor, trigger, time.time())
            con.execute("RELEASE watchlist_action")
        except Exception as ex:  # noqa: BLE001 - one failing list must not stop the others
            con.execute("ROLLBACK TO watchlist_action")
            con.execute("RELEASE watchlist_action")
            res["error"] = f"{type(ex).__name__}: {ex}"[:500]
        con.commit()
        out.append(res)
    return out


def case_hit_summary(case_key: str) -> list[dict]:
    """Per list: entries matched in this case (for overview insights)."""
    scon = store.connect()
    try:
        rows = scon.execute(
            "SELECT h.list_uid, w.name, w.priority, COUNT(DISTINCT h.entry_id), GROUP_CONCAT(DISTINCT h.matched), "
            "SUM(h.items), MAX(h.last_at) FROM wl_hits h JOIN watchlists w ON w.uid = h.list_uid "
            "WHERE h.case_key = ? GROUP BY h.list_uid ORDER BY CASE w.priority WHEN 'high' THEN 0 WHEN 'medium' "
            "THEN 1 ELSE 2 END, 4 DESC", (case_key,)).fetchall()
    finally:
        scon.close()
    return [{"list_uid": r[0], "list_name": r[1], "priority": r[2], "entries": r[3],
             "matched": (r[4] or "").split(","), "items": r[5] or 0, "last_at": iso(r[6])} for r in rows]


# ================================================================================================ hooks
def on_ingest_finalise(case, actor):
    from .intel import case_ident
    from analyser.edition import case_flags
    scon = store.connect()
    try:
        if not _live_entries(scon):
            return None
    finally:
        scon.close()
    ident = case_ident(case.db, case.path, case.id)
    writable = not case_flags(case.db)["read_only"]
    case.db.commit()

    def ca(action, a, target, detail):
        case.audit(action, actor=a, target=target, detail=detail)

    res = match_case(case.db, ident, actor, "after_ingest", ca, apply_actions=writable)
    return {"entries": res["entries"], "hits": len(res["hits"]), "new_hits": res["new_hits"]}


# ================================================================================================ routes
@router.get("/watchlists")
def get_lists():
    scon = store.connect()
    try:
        counts: dict = {}
        for uid, n in scon.execute("SELECT list_uid, COUNT(*) FROM wl_entries GROUP BY list_uid"):
            counts.setdefault(uid, {"entries": 0, "hits": 0, "cases": 0})["entries"] = n
        for uid, n, c in scon.execute("SELECT list_uid, COUNT(*), COUNT(DISTINCT case_key) FROM wl_hits "
                                      "GROUP BY list_uid"):
            counts.setdefault(uid, {"entries": 0, "hits": 0, "cases": 0}).update(hits=n, cases=c)
        rows = scon.execute("SELECT * FROM watchlists ORDER BY CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 "
                            "ELSE 2 END, name COLLATE NOCASE").fetchall()
        return {"lists": [_list_out(r, counts) for r in rows], "kinds": {k: v[0] for k, v in KINDS.items()},
                "priorities": list(PRIORITIES), "categories": list(CATEGORIES), "csv_columns": CSV_COLUMNS}
    finally:
        scon.close()


@router.post("/watchlists")
def create_list(request: Request, body: dict = Body(...)):
    f = _list_fields(body or {}, partial=False)
    actor = actor_of(request)
    uid = uuid.uuid4().hex
    now = time.time()
    scon = store.connect()
    try:
        with store.tx(scon):
            f.update(uid=uid, created_at=now, created_by=actor, updated_at=now, updated_by=actor)
            scon.execute(f"INSERT INTO watchlists({', '.join(f)}) VALUES ({', '.join('?' * len(f))})", list(f.values()))
            store.audit(scon, "watchlist.create", actor, uid, {k: v for k, v in f.items() if k != "uid"})
            res = None
            if isinstance(body.get("entries"), list):
                res = add_entries(scon, uid, body["entries"], actor)
        out = _list_out(_get_list(scon, uid))
        if res:
            out["import"] = res
        return out
    finally:
        scon.close()


@router.put("/watchlists/{uid}")
def update_list(uid: str, request: Request, body: dict = Body(...)):
    f = _list_fields(body or {}, partial=True)
    actor = actor_of(request)
    scon = store.connect()
    try:
        with store.tx(scon):
            old = _get_list(scon, uid)
            if f:
                f.update(updated_at=time.time(), updated_by=actor)
                scon.execute(f"UPDATE watchlists SET {', '.join(k + '=?' for k in f)} WHERE uid=?", [*f.values(), uid])
                store.audit(scon, "watchlist.update", actor, uid,
                            {"before": {k: old[k] for k in f if k in old.keys()}, "after": f})
        return _list_out(_get_list(scon, uid))
    finally:
        scon.close()


@router.delete("/watchlists/{uid}")
def delete_list(uid: str, request: Request):
    scon = store.connect()
    try:
        with store.tx(scon):
            r = _get_list(scon, uid)
            n = scon.execute("DELETE FROM wl_entries WHERE list_uid=?", (uid,)).rowcount
            scon.execute("DELETE FROM watchlists WHERE uid=?", (uid,))
            store.audit(scon, "watchlist.delete", actor_of(request), uid, {"name": r["name"], "entries": n,
                                                                           "hit_history_kept": True})
        return {"deleted": uid, "entries": n}
    finally:
        scon.close()


@router.get("/watchlists/{uid}/entries")
def list_entries(uid: str, q: str | None = None, kind: str | None = None):
    scon = store.connect()
    try:
        _get_list(scon, uid)
        w, p = ["list_uid=?"], [uid]
        if kind:
            w.append("kind=?")
            p.append(kind)
        if q:
            w.append("(value LIKE ? OR person LIKE ? OR note LIKE ?)")
            p += [f"%{q}%"] * 3
        rows = scon.execute(f"SELECT * FROM wl_entries WHERE {' AND '.join(w)} ORDER BY id", p).fetchall()
        hits = {r[0]: (r[1], r[2]) for r in scon.execute(
            "SELECT entry_id, COUNT(DISTINCT case_key), MAX(last_at) FROM wl_hits WHERE list_uid=? GROUP BY entry_id",
            (uid,))}
        out = []
        for r in rows:
            d = _entry_out(r)
            h = hits.get(r["id"])
            d["cases_hit"], d["last_hit"] = (h[0], iso(h[1])) if h else (0, None)
            out.append(d)
        return out
    finally:
        scon.close()


@router.post("/watchlists/{uid}/entries")
def post_entries(uid: str, request: Request, body: dict = Body(...)):
    entries = body.get("entries") if isinstance(body, dict) and "entries" in body else [body]
    if not isinstance(entries, list) or not entries:
        _bad("entries must be a non-empty list")
    scon = store.connect()
    try:
        with store.tx(scon):
            _get_list(scon, uid)
            res = add_entries(scon, uid, entries, actor_of(request))
        if len(entries) == 1 and res["invalid"]:
            _bad(res["invalid"][0]["error"])
        return res
    finally:
        scon.close()


@router.put("/watchlists/{uid}/entries/{eid}")
def put_entry(uid: str, eid: int, request: Request, body: dict = Body(...)):
    f: dict = {}
    for k in ("person", "note"):
        if k in body:
            f[k] = (str(body[k] or "").strip() or None)
    if "priority" in body:
        if body["priority"] not in (None, "", *PRIORITIES):
            _bad("invalid priority")
        f["priority"] = body["priority"] or None
    if "active" in body:
        f["active"] = 1 if body["active"] else 0
    if "expires_at" in body:
        f["expires_at"] = _time(body["expires_at"], "expires_at")
    scon = store.connect()
    try:
        with store.tx(scon):
            r = scon.execute("SELECT * FROM wl_entries WHERE id=? AND list_uid=?", (eid, uid)).fetchone()
            if r is None:
                _bad("Entry not found", 404)
            if f:
                scon.execute(f"UPDATE wl_entries SET {', '.join(k + '=?' for k in f)} WHERE id=?", [*f.values(), eid])
                store.audit(scon, "watchlist.entry.update", actor_of(request), f"{uid}/{eid}", f)
        return _entry_out(scon.execute("SELECT * FROM wl_entries WHERE id=?", (eid,)).fetchone())
    finally:
        scon.close()


@router.delete("/watchlists/{uid}/entries/{eid}")
def delete_entry(uid: str, eid: int, request: Request):
    scon = store.connect()
    try:
        with store.tx(scon):
            r = scon.execute("SELECT * FROM wl_entries WHERE id=? AND list_uid=?", (eid, uid)).fetchone()
            if r is None:
                _bad("Entry not found", 404)
            scon.execute("DELETE FROM wl_entries WHERE id=?", (eid,))
            store.audit(scon, "watchlist.entry.delete", actor_of(request), f"{uid}/{eid}",
                        {"kind": r["kind"], "value": r["value"]})
        return {"deleted": eid}
    finally:
        scon.close()


@router.post("/watchlists/{uid}/import")
def import_csv(uid: str, request: Request, body: dict = Body(...)):
    """{csv: text} or {path: file} - CSV with header kind,value[,person,note,priority,expires]."""
    text = body.get("csv") if isinstance(body, dict) else None
    src = "csv"
    if not text and isinstance(body, dict) and body.get("path"):
        try:
            with open(body["path"], encoding="utf-8-sig", errors="replace") as fh:
                text = fh.read(20_000_000)
            src = f"file:{body['path']}"
        except OSError as e:
            _bad(f"Cannot read file: {e}")
    if not text:
        _bad("Provide csv text or a path")
    try:
        rows = parse_csv(text)
    except ValueError as e:
        _bad(str(e))
    scon = store.connect()
    try:
        with store.tx(scon):
            _get_list(scon, uid)
            return {"rows": len(rows), **add_entries(scon, uid, rows, actor_of(request), source=src)}
    finally:
        scon.close()


@router.get("/watchlists/{uid}/export.csv")
def get_export(uid: str, request: Request):
    scon = store.connect()
    try:
        r = _get_list(scon, uid)
        text = export_csv(scon, uid)
        with store.tx(scon):
            store.audit(scon, "watchlist.export", actor_of(request), uid, {"name": r["name"]})
    finally:
        scon.close()
    fn = re.sub(r"[^A-Za-z0-9._-]+", "_", r["name"])[:60] or "watchlist"
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fn}.csv"'})


@router.get("/watchlists/hits")
def get_hits(case: str | None = None, list_uid: str | None = None, request: Request = None, limit: int = 500):
    """Hit history. ``case`` = API case id (resolved to its store key)."""
    w, p = [], []
    if case:
        from .intel import _ctx
        _, _, ident = _ctx(request, case)
        w.append("h.case_key=?")
        p.append(ident["case_key"])
    if list_uid:
        w.append("h.list_uid=?")
        p.append(list_uid)
    where = (" WHERE " + " AND ".join(w)) if w else ""
    scon = store.connect()
    try:
        rows = scon.execute(
            f"SELECT h.*, w.name AS list_name, w.priority AS list_priority, e.value AS entry_value, e.person, "
            f"e.priority AS entry_priority FROM wl_hits h LEFT JOIN watchlists w ON w.uid = h.list_uid "
            f"LEFT JOIN wl_entries e ON e.id = h.entry_id{where} ORDER BY h.last_at DESC, h.id DESC LIMIT ?",
            (*p, min(5000, max(1, limit)))).fetchall()
    finally:
        scon.close()
    return [{"id": r["id"], "list_uid": r["list_uid"], "list_name": r["list_name"] or "(deleted list)",
             "priority": r["entry_priority"] or r["list_priority"], "entry_id": r["entry_id"],
             "entry_value": r["entry_value"], "person": r["person"], "kind": r["kind"],
             "kind_label": KINDS.get(r["kind"], (r["kind"],))[0], "matched": r["matched"], "case_key": r["case_key"],
             "case_name": r["case_name"], "items": r["items"], "item_ids": json.loads(r["item_ids"] or "[]"),
             "first_at": iso(r["first_at"]), "last_at": iso(r["last_at"])} for r in rows]


@router.get("/watchlists/runs")
def get_runs(limit: int = 100):
    scon = store.connect()
    try:
        rows = scon.execute("SELECT * FROM wl_runs ORDER BY id DESC LIMIT ?", (min(1000, max(1, limit)),)).fetchall()
    finally:
        scon.close()
    return [{"id": r["id"], "case_key": r["case_key"], "case_name": r["case_name"], "at": iso(r["at"]),
             "trigger": r["trigger"], "actor": r["actor"], "entries": r["entries"], "hits": r["hits"],
             **(json.loads(r["detail"]) if r["detail"] else {})} for r in rows]


@router.post("/watchlists/match/{c}")
def match_now(c: str, request: Request, body: dict = Body(default={})):
    """Match the live watch lists against case ``c`` now (audited; actions applied unless the case is read-only)."""
    from .intel import _case_auditor, _ctx
    st, path, ident = _ctx(request, c)
    uids = (body or {}).get("list_uids")
    actor = actor_of(request)
    if ident["read_only"]:
        with st.ro(c) as case:
            return match_case(case.db, ident, actor, "manual", _case_auditor(st, path), False, uids)
    with st.rw(c) as case:
        return match_case(case.db, ident, actor, "manual",
                          lambda a, ac, t, d: case.audit(a, actor=ac, target=t, detail=d), True, uids)


@router.post("/watchlists/match-all")
def match_all(request: Request):
    """Match the live watch lists against every case of this workstation's index whose folder is reachable."""
    from analyser.core.case import Case
    from analyser.edition import case_flags
    from .intel import case_ident
    scon = store.connect()
    try:
        rows = scon.execute("SELECT case_key, name, path FROM cases").fetchall()
    finally:
        scon.close()
    actor = actor_of(request)
    out = []
    for r in rows:
        path = r["path"]
        if not path or not os.path.exists(os.path.join(path, "case.db")):
            out.append({"case": r["name"], "skipped": "case folder not reachable"})
            continue
        try:
            case = Case(path, readonly=True)
            ro = case_flags(case.db)["read_only"]
            case.close()
            case = Case(path, readonly=ro)
            try:
                ident = case_ident(case.db, path)
                aud = None if ro else (lambda a, ac, t, d, _c=case: (_c.audit(a, actor=ac, target=t, detail=d),
                                                                      _c.db.commit()))
                if ro:
                    st = state_of(request)
                    aud = (lambda a, ac, t, d, _p=path: st.audit(_p, a, ac, t, d))
                res = match_case(case.db, ident, actor, "manual_all", aud, apply_actions=not ro)
                if not ro:
                    case.db.commit()
                out.append({"case": ident["name"], "hits": len(res["hits"]), "new_hits": res.get("new_hits", 0)})
            finally:
                case.close()
        except Exception as e:  # noqa: BLE001
            out.append({"case": r["name"], "error": f"{type(e).__name__}: {e}"[:300]})
    return {"cases": out}


@router.get("/watchlists/audit")
def get_audit(limit: int = 200):
    scon = store.connect()
    try:
        rows = scon.execute("SELECT * FROM audit WHERE action LIKE 'watchlist.%' ORDER BY id DESC LIMIT ?",
                            (min(5000, max(1, limit)),)).fetchall()
    finally:
        scon.close()
    return [{"id": r["id"], "at": iso(r["at"]), "actor": r["actor"], "action": r["action"], "target": r["target"],
             "detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows]
