"""Person profile: everything the case holds about one examiner-defined person (analyser/features/persons.py).

Sections: identifiers (with the evidence each was attached on), aliases (names under which the identifiers are
recorded), photo, contact cards, devices, communications (summary, counterparts, list), e-mails, money
(``finance.transaction`` records: on the person's own devices, and where the person is the counterparty), locations
(colocation.fixes), watch-list hits and identifiers seen in other cases (shared intelligence store), findings,
chronology facts naming the person, and the decision history. Export to Word, PDF and Excel (audited with SHA-256).

Read-only: building a profile changes nothing.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import time
from collections import Counter
from datetime import datetime, timezone

from fastapi import HTTPException

from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION

from . import persons_graph as G
from .persons import LABEL, comms_where, decisions, identifiers_of, person_context, person_row

MAX_LIST = 300
MAX_TIMELINE = 20000


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def _me(party: str, ctx: dict, ev, keyset: set, names: set) -> bool:
    if party == "(device owner)":
        return ev in ctx["devices"]
    return party in keyset or party.casefold() in names


def _counterpart_label(party: str, g, assigned: dict, pnames: dict) -> dict:
    c = G.classify(party)
    out = {"party": party}
    if c:
        k = G.nkey(c[0], c[1])
        out["key"] = k
        pid = assigned.get(k)
        if pid:
            out.update(person_id=pid, person=pnames.get(pid))
        al = G.top_aliases(g, [k], 1)
        if al:
            out["alias"] = al[0]["name"]
    return out


def _ev_rows(con, ids) -> dict:
    out = {}
    for part in chunks(sorted(set(i for i in ids if i is not None))):
        for iid, ev in con.execute(f"SELECT id, evidence_id FROM items WHERE id IN ({qmarks(len(part))})", part):
            out[iid] = ev
    return out


# ============================================================================ sections
def comms_summary(con, pid: int, ctx: dict, g, assigned: dict, pnames: dict) -> dict:
    w, prm = comms_where(ctx)
    if not prm:
        return {"total": 0, "channels": [], "counterparts": []}
    chans = [{"channel": ch, "count": n, "first": iso(a), "last": iso(b)} for ch, n, a, b in con.execute(
        f"SELECT channel, COUNT(*), MIN(ts), MAX(ts) FROM comms c WHERE {w} GROUP BY channel ORDER BY 2 DESC", prm)]
    keyset, names = set(ctx["keys"]), {n.casefold() for n in ctx["names"]}
    cp: Counter = Counter()
    sent: Counter = Counter()
    rows = con.execute(f"SELECT sender, recipient, item_id, COUNT(*) FROM comms c WHERE {w} "
                       f"GROUP BY sender, recipient, item_id", prm).fetchall()
    evmap = _ev_rows(con, [r[2] for r in rows if "(device owner)" in (r[0], r[1])])
    for snd, rcp, item_id, n in rows:
        ev = evmap.get(item_id)
        if _me(snd, ctx, ev, keyset, names):
            other = rcp
        elif _me(rcp, ctx, ev, keyset, names):
            other = snd
        else:
            other = snd
        key = (other, ev if other == "(device owner)" else None)
        cp[key] += n
        if _me(snd, ctx, ev, keyset, names):
            sent[key] += n
    devs = {str(r[0]): r[1] for r in con.execute("SELECT id, label FROM evidence")}
    top = []
    for (party, ev), n in cp.most_common(30):
        if party == "(device owner)" and ev is not None:
            o = {"party": f"(device owner of {devs.get(str(ev), 'evidence ' + str(ev))})", "key": f"device:{ev}"}
            pid = assigned.get(f"device:{ev}")
            if pid:
                o.update(person_id=pid, person=pnames.get(pid))
        else:
            o = _counterpart_label(party, g, assigned, pnames)
        o.update(count=n, sent=sent.get((party, ev), 0), received=n - sent.get((party, ev), 0))
        top.append(o)
    return {"total": sum(c["count"] for c in chans), "channels": chans, "counterparts": top}


def comms_page(con, pid: int, channel: str | None, page: int, page_size: int) -> dict:
    if not person_row(con, pid):
        _bad(f"Person not found: {pid}", 404)
    ctx = person_context(con, pid)
    w, prm = comms_where(ctx)
    if not prm:
        return {"total": 0, "page": page, "page_size": page_size, "items": []}
    if channel:
        w += " AND c.channel = ?"
        prm = [*prm, channel]
    total = con.execute(f"SELECT COUNT(*) FROM comms c WHERE {w}", prm).fetchone()[0]
    rows = con.execute(
        f"SELECT c.id, c.channel, c.sender, c.recipient, c.ts, c.item_id, c.artifact_id, a.title, i.name, i.vpath, "
        f"i.evidence_id FROM comms c LEFT JOIN artifacts a ON a.id = c.artifact_id LEFT JOIN items i ON i.id = c.item_id "
        f"WHERE {w} ORDER BY c.ts IS NULL, c.ts DESC, c.id DESC LIMIT ? OFFSET ?",
        [*prm, page_size, (page - 1) * page_size]).fetchall()
    keyset, names = set(ctx["keys"]), {n.casefold() for n in ctx["names"]}
    items = []
    for r in rows:
        out = _me(r[2], ctx, r[10], keyset, names)
        items.append({"id": r[0], "channel": r[1], "sender": r[2], "recipient": r[3], "ts": iso(r[4]), "item_id": r[5],
                      "artifact_id": r[6], "title": r[7], "item_name": r[8], "vpath": r[9],
                      "direction": "out" if out else "in"})
    return {"total": total, "page": page, "page_size": page_size, "items": items}


def emails_of(con, ctx: dict, limit: int = MAX_LIST) -> list[dict]:
    em = ctx["emails"]
    w, prm = comms_where(ctx)
    conds, p2 = [], []
    if prm:
        conds.append(f"e.item_id IN (SELECT c.item_id FROM comms c WHERE c.channel = 'email' AND {w})")
        p2 += prm
    if em:
        conds.append(f"e.from_addr IN ({qmarks(len(em))})")
        p2 += em
    if not conds:
        return []
    out = []
    for iid, subj, frm, to, sent, sha, vpath in con.execute(
            f"SELECT e.item_id, e.subject, e.from_addr, e.to_addrs, e.sent_at, i.sha256, i.vpath FROM emails e "
            f"JOIN items i ON i.id = e.item_id WHERE {' OR '.join(conds)} ORDER BY e.sent_at DESC LIMIT ?",
            [*p2, limit]):
        out.append({"item_id": iid, "subject": subj, "from": frm, "to": jloads(to, []) or [], "sent_at": iso(sent),
                    "sha256": sha, "vpath": vpath})
    return out


def money(con, ctx: dict, limit: int = MAX_LIST) -> dict:
    from .devices import CREDIT, DEBIT, FIN_KEYS
    upis = {v for k, v, _ in ctx["idents"] if k == "upi"}
    accts = {v for k, v, _ in ctx["idents"] if k == "bank_account"}
    phones = {v for k, v, _ in ctx["idents"] if k == "phone"}
    devs = set(ctx["devices"])
    rows, tot = [], {"own": {"debit": 0.0, "credit": 0.0, "count": 0}, "counterparty": {"debit": 0.0, "credit": 0.0,
                                                                                        "count": 0}}

    def pick(d, key):
        for k in FIN_KEYS[key]:
            if d.get(k) not in (None, ""):
                return d[k]
        return None
    for aid, iid, ts, data, ev, vpath in con.execute(
            "SELECT a.id, a.item_id, a.ts, a.data, i.evidence_id, i.vpath FROM artifacts a JOIN items i ON i.id = a.item_id "
            "WHERE a.type = 'finance.transaction' ORDER BY a.ts"):
        d = jloads(data, {}) or {}
        cp = pick(d, "counterparty")
        cpn = G.norm_value("upi", cp) if cp else None
        cpa = G.norm_value("bank_account", cp) if cp else None
        role = None
        if ev in devs:
            role = "own"
        elif (cpn and cpn[0] in upis) or (cpa and cpa[0] in accts) or (
                cpn and ("+91" + cpn[0].split("@")[0]) in phones):
            role = "counterparty"
        if not role:
            continue
        dr = str(pick(d, "direction") or "").lower()
        dirn = "debit" if dr in DEBIT else "credit" if dr in CREDIT else "unknown"
        try:
            amt = float(pick(d, "amount"))
        except (TypeError, ValueError):
            amt = None
        t = tot[role]
        t["count"] += 1
        if amt is not None and dirn in ("debit", "credit"):
            t[dirn] = round(t[dirn] + amt, 2)
        if len(rows) < limit:
            rows.append({"artifact_id": aid, "item_id": iid, "ts": iso(ts), "role": role, "direction": dirn,
                         "amount": amt, "currency": pick(d, "currency") or "INR", "counterparty": cp,
                         "counterparty_name": pick(d, "counterparty_name"), "upi_ref": pick(d, "upi_ref"),
                         "bank": pick(d, "bank"), "account": pick(d, "account"), "vpath": vpath})
    return {"totals": tot, "items": rows,
            "note": "'own' = transaction records on the person's devices (the device owner's account); "
                    "'counterparty' = records anywhere in the case naming one of the person's UPI IDs / accounts. "
                    "Amounts are as parsed from the records (SMS / app); totals ignore records without an amount."}


def locations(con, pid: int, limit: int = MAX_LIST) -> dict:
    from . import colocation as CL
    subj = CL.subject(con, f"person:{pid}")
    fx = CL.fixes(con, subj, kinds=("gps",))
    places: Counter = Counter()
    from . import locations as L
    items = []
    for f in fx:
        p = L.nearest_place(f["lat"], f["lon"])
        if p:
            places[f"{p['name']}, {p['country'] or ''}".strip(", ")] += 1
        if len(items) < limit:
            items.append({**{k: f.get(k) for k in ("lat", "lon", "acc", "artifact_id", "item_id", "evidence_id", "vpath",
                                                   "source", "basis", "attribution", "time_basis", "time_uncertain")},
                          "ts": iso(f["t"]), "place": p, "maps_url": L.maps_url(f["lat"], f["lon"]),
                          "attribution_label": CL.ATTR_LABEL.get(f["attribution"])})
    by_attr = Counter(f["attribution"] for f in fx)
    return {"total": len(fx), "by_attribution": dict(by_attr), "places": [{"place": k, "count": n} for k, n in
                                                                          places.most_common(15)],
            "first": iso(fx[0]["t"]) if fx else None, "last": iso(fx[-1]["t"]) if fx else None, "items": items}


def devices(con, ctx: dict) -> list[dict]:
    out = []
    for ev in ctx["devices"]:
        r = con.execute("SELECT e.id, e.label, c.name, e.item_count FROM evidence e LEFT JOIN custodians c "
                        "ON c.id = e.custodian_id WHERE e.id=?", (ev,)).fetchone()
        if not r:
            continue
        d = {"evidence_id": r[0], "label": r[1], "custodian": r[2], "items": r[3]}
        a = con.execute("SELECT a.data FROM artifacts a JOIN items i ON i.id = a.item_id WHERE i.evidence_id=? AND "
                        "a.type IN ('device.info', 'phone.device') ORDER BY a.id LIMIT 1", (ev,)).fetchone()
        if a:
            x = jloads(a[0], {}) or {}
            d["device"] = {k: x.get(k) for k in ("make", "model", "os", "os_version", "serial", "imei") if x.get(k)}
        out.append(d)
    return out


def contact_cards(con, g, keys: list[str], limit: int = 60) -> list[dict]:
    aids = []
    for k in keys:
        n = g.nodes.get(k)
        if n:
            aids += n.get("arts", [])
    aids = sorted(set(aids))[:500]
    out = []
    for part in chunks(aids):
        for aid, iid, typ, title, data, ev, vpath in con.execute(
                f"SELECT a.id, a.item_id, a.type, a.title, a.data, i.evidence_id, i.vpath FROM artifacts a JOIN items i "
                f"ON i.id = a.item_id WHERE a.id IN ({qmarks(len(part))})", part):
            d = jloads(data, {}) or {}
            photo = d.get("photo_item_id") or d.get("thumbnail_item_id")
            out.append({"artifact_id": aid, "item_id": iid, "type": typ, "title": title, "evidence_id": ev,
                        "vpath": vpath, "app": d.get("app"), "name": d.get("name"),
                        "photo_item_id": photo if isinstance(photo, int) else None,
                        "has_photo": bool(photo or d.get("photo") or d.get("photo_sha256") or d.get("thumbnail"))})
    out.sort(key=lambda x: (x["type"] != "contact", x["artifact_id"]))
    return out[:limit]


def intel(con, ctx: dict, person_names: list[str], st=None, path: str | None = None, case_id: str | None = None) -> dict:
    """Watch-list hits and cross-case sightings for the person's identifiers (shared store; read only)."""
    res = {"watchlist": [], "other_cases": [], "available": False}
    if not path:
        return res
    try:
        from . import intel_store as store
        from .intel import case_ident, case_identifiers, cross_case
        if not os.path.exists(store.store_path()):
            return res
        res["available"] = True
        ident = case_ident(con, path, case_id)
        values = {(k, v) for k, v, _ in ctx["idents"]}
        nkeys = {G.name_key(n) for n in person_names if G.name_key(n)}
        scon = store.connect()
        try:
            rows = scon.execute(
                "SELECT h.kind, h.matched, h.items, h.item_ids, h.first_at, h.last_at, w.name, w.priority, e.value, "
                "e.person, e.priority FROM wl_hits h LEFT JOIN watchlists w ON w.uid = h.list_uid LEFT JOIN wl_entries e "
                "ON e.id = h.entry_id WHERE h.case_key = ?", (ident["case_key"],)).fetchall()
        finally:
            scon.close()
        for kind, matched, items, item_ids, first, last, lname, lprio, evalue, eperson, eprio in rows:
            hit = None
            r = G.norm_value(kind, matched) if kind in G.KINDS else None
            if r and (kind, r[0]) in values:
                hit = "identifier"
            elif kind == "phone" and r and ("whatsapp", r[0].lstrip("+")) in values:
                hit = "identifier"
            elif kind in ("name", "alias") and G.name_key(matched) in nkeys:
                hit = "name (weak: names only)"
            elif eperson and G.name_key(eperson) in nkeys and r and (kind, r[0]) in values:
                hit = "identifier"
            if hit:
                res["watchlist"].append({"list": lname or "(deleted list)", "priority": eprio or lprio, "kind": kind,
                                         "matched": matched, "entry": evalue, "entry_person": eperson, "match": hit,
                                         "items": items, "first_at": iso(first), "last_at": iso(last)})
        idents = case_identifiers(con)
        ents = set(ctx["entity_ids"])
        sub = {k: v for k, v in idents.items() if v.get("entity_id") in ents or
               (k[0] == "imei" and ("imei", k[1][:14]) in values) or (k[0] == "phone" and ("phone", k[1]) in values)}
        if sub:
            cc = cross_case(con, ident, st, idents=sub)
            res["other_cases"] = cc["hits"]
            res["note"] = cc["note"]
    except Exception as e:  # noqa: BLE001 - the shared store is optional
        res["error"] = f"Intelligence store not readable: {e}"
    return res


def findings_of(con, pid: int, ctx: dict, limit: int = 500) -> list[dict]:
    ents = ctx["entity_ids"]
    w = ["f.item_id IN (SELECT item_id FROM person_items WHERE person_id = ?)"]
    p: list = [pid]
    if ents:
        w.append(f"f.entity_id IN ({qmarks(len(ents))})")
        p += ents
    cw, cp = comms_where(ctx)
    if cp:
        w.append(f"f.artifact_id IN (SELECT c.artifact_id FROM comms c WHERE c.artifact_id IS NOT NULL AND {cw})")
        p += cp
    return [{"id": r[0], "title": r[1], "significance": r[2], "item_id": r[3], "created_at": iso(r[4])}
            for r in con.execute(f"SELECT f.id, f.title, f.significance, f.item_id, f.created_at FROM findings f WHERE "
                                 f"{' OR '.join(w)} ORDER BY f.id LIMIT ?", [*p, limit])]


def facts_of(con, names: list[str]) -> list[dict]:
    ns = sorted({n.casefold() for n in names if n})
    if not ns:
        return []
    try:
        return [{"id": r[0], "date_local": r[1], "description": r[2], "status": r[3]} for r in con.execute(
            f"SELECT DISTINCT f.id, f.date_local, f.description, f.status FROM chrono_facts f JOIN chrono_fact_people p "
            f"ON p.fact_id = f.id WHERE lower(p.person) IN ({qmarks(len(ns))}) ORDER BY f.ts", ns)]
    except Exception:  # noqa: BLE001 - chronology tables absent in very old cases
        return []


def build_profile(con, pid: int, st=None, path: str | None = None, case_id: str | None = None) -> dict:
    p = person_row(con, pid)
    if not p:
        _bad(f"Person not found: {pid}", 404)
    from .persons import assigned_map
    ctx = person_context(con, pid)
    g = G.graph(con)
    assigned = assigned_map(con)
    pnames = {r[0]: r[1] for r in con.execute("SELECT id, name FROM persons")}
    idents = identifiers_of(con, pid)
    keys = [i["key"] for i in idents]
    for i in idents:
        n = g.nodes.get(i["key"])
        i["activity"] = g.activity.get(i["key"], 0)
        i["records"] = len(n["items"]) if n else 0
        i["aliases"] = [a["name"] for a in G.top_aliases(g, [i["key"]], 3)]
        i["shared"] = i["key"] in g.shared
    aliases = G.top_aliases(g, keys, 20)
    names = [p["name"]] + [a["name"] for a in aliases[:10]]
    item_count = con.execute("SELECT COUNT(DISTINCT item_id) FROM person_items WHERE person_id=?", (pid,)).fetchone()[0]
    prof = {
        "person": {**p, "created_at": iso(p["created_at"]), "updated_at": iso(p.get("updated_at"))},
        "label": LABEL, "identifiers": idents, "aliases": aliases,
        "photo_item_id": p.get("photo_item_id"),
        "contact_cards": contact_cards(con, g, keys),
        "devices": devices(con, ctx),
        "comms": comms_summary(con, pid, ctx, g, assigned, pnames),
        "emails": emails_of(con, ctx),
        "money": money(con, ctx),
        "locations": locations(con, pid),
        "intel": intel(con, ctx, names, st, path, case_id),
        "findings": findings_of(con, pid, ctx),
        "facts": facts_of(con, names),
        "decisions": decisions(con, 200, pid),
        "items": item_count,
        "generated_at": iso(time.time()),
        "engine": {"persons_graph": G.VERSION, "tool_version": TOOL_VERSION},
    }
    if not prof["photo_item_id"]:
        ph = next((c["photo_item_id"] for c in prof["contact_cards"] if c.get("photo_item_id")), None)
        if ph:
            prof["photo_item_id"], prof["photo_basis"] = ph, "contact card photo"
    elif prof["photo_item_id"]:
        prof["photo_basis"] = "chosen by the examiner"
    return prof


def timeline(con, pid: int) -> list[dict]:
    if not person_row(con, pid):
        _bad(f"Person not found: {pid}", 404)
    ctx = person_context(con, pid)
    ev = []
    w, prm = comms_where(ctx)
    keyset, names = set(ctx["keys"]), {n.casefold() for n in ctx["names"]}
    if prm:
        for cid, ch, snd, rcp, ts, iid, aid, title, evid in con.execute(
                f"SELECT c.id, c.channel, c.sender, c.recipient, c.ts, c.item_id, c.artifact_id, a.title, i.evidence_id "
                f"FROM comms c LEFT JOIN artifacts a ON a.id = c.artifact_id LEFT JOIN items i ON i.id = c.item_id "
                f"WHERE {w} AND c.ts IS NOT NULL ORDER BY c.ts DESC LIMIT ?", [*prm, MAX_TIMELINE]):
            out = _me(snd, ctx, evid, keyset, names)
            ev.append({"ts": iso(ts), "_t": ts, "kind": ch, "direction": "out" if out else "in",
                       "text": f"{ch}: {'to' if out else 'from'} {rcp if out else snd}" + (f" — {title}" if title else ""),
                       "item_id": iid, "artifact_id": aid})
    m = money(con, ctx, limit=MAX_TIMELINE)
    for r in m["items"]:
        if r["ts"]:
            ev.append({"ts": r["ts"], "_t": None, "kind": "money", "direction": r["direction"],
                       "text": f"{r['direction']} {r['amount'] if r['amount'] is not None else '?'} {r['currency']} "
                               f"{'with' if r['role'] == 'own' else 'from own device of other party:'} "
                               f"{r['counterparty_name'] or r['counterparty'] or ''}".strip(),
                       "item_id": r["item_id"], "artifact_id": r["artifact_id"]})
    loc = locations(con, pid, limit=MAX_TIMELINE)
    for r in loc["items"]:
        if r["ts"]:
            ev.append({"ts": r["ts"], "_t": None, "kind": "location", "direction": None,
                       "text": f"{r['lat']:.5f}, {r['lon']:.5f}" + (f" (near {r['place']['name']})" if r.get("place") else "")
                               + f" — {r['attribution_label']}", "item_id": r["item_id"], "artifact_id": r["artifact_id"]})
    ev.sort(key=lambda e: (e["ts"] or "", e.get("artifact_id") or 0), reverse=True)
    for e in ev:
        e.pop("_t", None)
    return ev


# ============================================================================ export
def _tzf(tz_name):
    from .report_render.common import resolve_tz
    tz, label = resolve_tz(tz_name or "UTC")
    if tz is None:
        tz, label = resolve_tz("UTC")
    return tz, label


def _t(s: str | None, tz) -> str:
    if not s:
        return ""
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return s


def profile_tables(prof: dict, comms: list[dict], tz, zone: str) -> list[tuple[str, list[str], list[list]]]:
    T = lambda s: _t(s, tz)  # noqa: E731
    tabs = []
    tabs.append(("Identifiers", ["Kind", "Identifier", "Added by / at", "How it was linked", "Records", "Comms"],
                 [[i["kind_label"], i["display"] or i["value"], f"{i.get('added_by') or ''} {T(i['added_at'])}",
                   (i["source"] + ": " + "; ".join(x for lk in ((i.get("basis") or {}).get("links") or [])
                                                   for x in lk.get("explain", [])[:1]))[:600] if i.get("basis") else i["source"],
                   i["records"], i["activity"]] for i in prof["identifiers"]]))
    tabs.append(("Names recorded for these identifiers (aliases)", ["Name", "Times recorded", "Recorded in"],
                 [[a["name"], a["count"], ", ".join(a["sources"])] for a in prof["aliases"]]))
    tabs.append(("Devices", ["Evidence", "Custodian", "Device", "Items"],
                 [[d["label"], d.get("custodian") or "", ", ".join(f"{k}: {v}" for k, v in (d.get("device") or {}).items()),
                   d.get("items") or ""] for d in prof["devices"]]))
    c = prof["comms"]
    tabs.append(("Communications by channel", ["Channel", "Records", f"First ({zone})", f"Last ({zone})"],
                 [[x["channel"], x["count"], T(x["first"]), T(x["last"])] for x in c["channels"]]))
    tabs.append(("Most frequent counterparts", ["Counterpart", "Known as", "Person", "Records", "Sent", "Received"],
                 [[x["party"], x.get("alias") or "", (f"#{x['person_id']} {x['person']}" if x.get("person_id") else ""),
                   x["count"], x["sent"], x["received"]] for x in c["counterparts"]]))
    tabs.append((f"Communications (latest {len(comms)})", [f"Time ({zone})", "Channel", "Dir.", "From", "To", "Record",
                                                          "Item"],
                 [[T(x["ts"]), x["channel"], x["direction"], x["sender"], x["recipient"], (x.get("title") or "")[:300],
                   f"#{x['item_id']} {x.get('vpath') or ''}"] for x in comms]))
    tabs.append(("E-mails", [f"Sent ({zone})", "From", "To", "Subject", "Item / SHA-256"],
                 [[T(e["sent_at"]), e["from"] or "", ", ".join(e["to"][:5]), e["subject"] or "",
                   f"#{e['item_id']} {e.get('sha256') or ''}"] for e in prof["emails"]]))
    m = prof["money"]
    tabs.append(("Money (finance records)", [f"Time ({zone})", "Role", "Direction", "Amount", "Counterparty", "Name",
                                             "Reference", "Record"],
                 [[T(r["ts"]), r["role"], r["direction"], "" if r["amount"] is None else f"{r['amount']:,.2f} {r['currency']}",
                   r["counterparty"] or "", r["counterparty_name"] or "", r["upi_ref"] or "",
                   f"artifact {r['artifact_id']}"] for r in m["items"]]))
    lo = prof["locations"]
    tabs.append(("Locations", [f"Time ({zone})", "Lat, lon", "Near", "Basis", "Time basis", "Record"],
                 [[T(r["ts"]), f"{r['lat']:.6f}, {r['lon']:.6f}", (r.get("place") or {}).get("name") or "",
                   r["attribution_label"] or "", (r.get("time_basis") or "") + (" (uncertain)" if r.get("time_uncertain") else ""),
                   f"artifact {r['artifact_id']} · item {r['item_id']}"] for r in lo["items"]]))
    it = prof["intel"]
    tabs.append(("Watch-list hits", ["List", "Priority", "Kind", "Matched", "Entry person", "Match", "Items"],
                 [[w["list"], w.get("priority") or "", w["kind"], w["matched"], w.get("entry_person") or "", w["match"],
                   w.get("items") or ""] for w in it.get("watchlist", [])]))
    tabs.append(("Identifiers seen in other cases", ["Kind", "Identifier", "Other cases"],
                 [[h.get("label") or h["type"], h["value"], f"{len(h['other_cases'])}: " + ", ".join(
                     dict.fromkeys(o["name"] or o["case_key"] for o in h["other_cases"]))]
                  for h in it.get("other_cases", [])]))
    tabs.append(("Findings", ["#", "Title", "Significance", "Item"],
                 [[f["id"], f["title"], f["significance"], f.get("item_id") or ""] for f in prof["findings"]]))
    tabs.append(("Decision history (how this profile was built)", [f"Time ({zone})", "By", "Decision", "Undone"],
                 [[T(d["at"]), d.get("actor") or "", f"#{d['id']} {d['summary']}", T(d.get("undone_at")) or ""]
                  for d in prof["decisions"]]))
    return tabs


def render_table_doc(con, fmt: str, title: str, meta: list[tuple[str, str]], tables, gen: float) -> bytes:
    """Generic landscape Word / PDF document: title, key-value block, then one table per section."""
    ci = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    gtxt = datetime.fromtimestamp(gen, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    head_meta = [("Case", ci.get("name") or "—"), ("Generated", f"{gtxt} by {TOOL_NAME} {TOOL_VERSION}"), *meta]
    if fmt == "docx":
        from docx import Document
        from docx.enum.section import WD_ORIENT
        from docx.shared import Mm, Pt, RGBColor

        from .report_render import docx_render as DR
        doc = Document()
        sec = doc.sections[0]
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = Mm(297), Mm(210)
        for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
            setattr(sec, side, Mm(14))
        DR._style_font(doc.styles["Normal"], size=8.5)
        h = doc.add_heading(title, level=1)
        for run in h.runs:
            run.font.color.rgb = RGBColor.from_string("1B3A5C")
        for k, v in head_meta:
            pp = doc.add_paragraph()
            pp.add_run(f"{k}: ").bold = True
            r = pp.add_run(str(v))
            r.font.size = Pt(8)
        for heading, cols, rows in tables:
            doc.add_heading(heading, level=2)
            if not rows:
                doc.add_paragraph("None.").runs[0].italic = True
                continue
            t = doc.add_table(rows=1, cols=len(cols))
            DR._table_props(t, {k: (4, "#C8D0DB") for k in ("top", "left", "bottom", "right", "insideH", "insideV")})
            for cell, txt in zip(t.rows[0].cells, cols):
                cell.text = ""
                cell.paragraphs[0].add_run(str(txt)).bold = True
                DR._cell_shade(cell, "#EAF0F6")
            DR._repeat_header(t.rows[0])
            for row in rows:
                cells = t.add_row().cells
                for cell, txt in zip(cells, row):
                    cell.text = ""
                    lines = str("" if txt is None else txt).split("\n")
                    para = cell.paragraphs[0]
                    for j, ln in enumerate(lines):
                        run = para.add_run(ln)
                        run.font.size = Pt(7.5)
                        if j < len(lines) - 1:
                            run.add_break()
        doc.core_properties.title = title
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    from .report_render import pdf_render as PR
    PR.register_fonts()
    body = ParagraphStyle("b", fontName=PR.SANS, fontSize=7.5, leading=9.2)
    head = ParagraphStyle("h", parent=body, fontName=PR.SANS_B, textColor=colors.HexColor("#1B3A5C"))
    h1 = ParagraphStyle("h1", fontName=PR.SANS_B, fontSize=15, leading=19, textColor=colors.HexColor("#1B3A5C"))
    h2 = ParagraphStyle("h2", fontName=PR.SANS_B, fontSize=10.5, leading=14, textColor=colors.HexColor("#1B3A5C"),
                        spaceBefore=6)

    def P(text, style=body):
        return Paragraph(PR.markup(str("" if text is None else text), style.fontName)[0], style)
    buf = io.BytesIO()
    width = landscape(A4)[0] - 24 * mm
    with PR._LOCK:
        doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm,
                                bottomMargin=14 * mm, title=title, author=TOOL_NAME, invariant=1)
        story = [P(title, h1), Spacer(1, 2 * mm)]
        for k, v in head_meta:
            story.append(P(f"{k}: {v}"))
        for heading, cols, rows in tables:
            story.append(P(heading, h2))
            if not rows:
                story.append(P("None."))
                continue
            data = [[P(c, head) for c in cols]] + [[P(x) for x in row] for row in rows]
            tbl = LongTable(data, colWidths=[width / len(cols)] * len(cols), repeatRows=1)
            tbl.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C8D0DB")),
                                     ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF0F6")),
                                     ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            story.append(tbl)

        def footer(canvas, d):
            canvas.saveState()
            canvas.setFont(PR.SANS, 7)
            canvas.drawString(12 * mm, 7 * mm, f"{ci.get('name') or ''} — {title}")
            canvas.drawRightString(landscape(A4)[0] - 12 * mm, 7 * mm, f"Page {d.page}")
            canvas.restoreState()
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def export(case, pid: int, fmt: str, actor: str | None, tz_name: str | None = None, st=None, path=None,
           case_id=None) -> dict:
    if fmt not in ("docx", "pdf", "xlsx"):
        _bad("format must be docx, pdf or xlsx")
    con = case.db
    prof = build_profile(con, pid, st, path, case_id)
    comms = comms_page(con, pid, None, 1, 500)["items"]
    tz, zone = _tzf(tz_name)
    gen = time.time()
    p = prof["person"]
    title = f"Person profile: {p['name']} (#{pid})"
    meta = [("Status", p["status"]), ("Notes", p.get("notes") or "—"), ("Time zone of times", zone),
            ("Items reached by the identifiers", prof["items"]), ("Communications", prof["comms"]["total"]),
            ("Location records", prof["locations"]["total"]), ("Work product", LABEL),
            ("Method", f"persons engine v{G.VERSION}; link confidences {json.dumps(G.CONF)}; times are "
                       f"shown in {zone}; source values are UTC epochs.")]
    tables = profile_tables(prof, comms, tz, zone)
    if fmt == "xlsx":
        data = _xlsx(con, title, meta, tables, tz, zone, gen, actor)
    else:
        data = render_table_doc(con, fmt, title, meta, tables, gen)
    out_dir = os.path.join(case.path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    name = f"person-{pid}-{datetime.fromtimestamp(gen, timezone.utc):%Y%m%d-%H%M%S}.{fmt}"
    fpath = os.path.join(out_dir, name)
    with open(fpath + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(fpath + ".tmp", fpath)
    sha = hashlib.sha256(data).hexdigest()
    case.audit("persons.export", actor=actor, target=name, detail={
        "person": pid, "format": fmt, "file": name, "sha256": sha, "bytes": len(data), "zone": zone,
        "identifiers": len(prof["identifiers"]), "tool_version": TOOL_VERSION})
    return {"file": name, "sha256": sha, "bytes": len(data), "format": fmt}


def _xlsx(con, title, meta, tables, tz, zone, gen, actor) -> bytes:
    import tempfile

    from .xlsx_export import Book, col
    book = Book(tz, zone)
    for heading, cols, rows in tables:
        sh = book.sheet(heading[:31], [col(f"c{i}", h, "text") for i, h in enumerate(cols)])
        for r in rows:
            sh.append(list(r))
    ci = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    book.write_source([("Export", title), ("Case", ci.get("name")), ("Tool", f"{TOOL_NAME} {TOOL_VERSION}"),
                       ("Generated at (UTC)", datetime.fromtimestamp(gen, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")),
                       ("Generated by", actor or "(not recorded)"), *meta,
                       ("File integrity", "The SHA-256 of this workbook is recorded in the case audit log "
                                          "(action 'persons.export').")])
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as fh:
        tmp = fh.name
    try:
        book.save(tmp)
        with open(tmp, "rb") as fh:
            return fh.read()
    finally:
        os.remove(tmp)
