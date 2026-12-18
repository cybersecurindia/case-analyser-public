"""Person profiles: examiner-controlled entity resolution (docs/validation/persons.md).

The examiner decides which identifiers (phone numbers, e-mail addresses, WhatsApp / Telegram / Signal / Instagram /
Facebook accounts, UPI IDs, bank accounts, IMEIs, devices, custodians) belong to ONE person. The tool only
SUGGESTS (analyser/features/persons_graph.py: explainable evidence + a fixed heuristic confidence); nothing is
merged automatically, and names alone never produce more than a weak "possible match" hint.

Every change is a DECISION made of primitive operations (create person, set a field, attach / move / detach an
identifier, reject a suggestion). Decisions are audited (``persons.<action>``) and reversible: undo applies the inverse
operations, newest first, after checking that nothing later changed the same rows (otherwise 409: undo the later
decision first). An undo is itself a decision and is audited.

  GET    /api/cases/{c}/persons?q=&status=active|merged|deleted|all     -> {items, counts}
  POST   /api/cases/{c}/persons                {name, notes?, identifiers?: [{kind, value}], move?: bool} -> Person
  GET    /api/cases/{c}/persons/suggestions    ?min_conf=0.6&type=&q=&page=&page_size= -> {items, counts, params}
  POST   /api/cases/{c}/persons/suggestions/accept   {sig, name?, keys?: [node keys]} -> {decision, person}
  POST   /api/cases/{c}/persons/suggestions/reject   {sig} | {pair: [keyA, keyB]} -> {decision}
  GET    /api/cases/{c}/persons/decisions      ?limit= -> {items}
  POST   /api/cases/{c}/persons/decisions/{d}/undo   -> {decision}
  GET    /api/cases/{c}/persons/lookup         ?q=   -> {matches: [{kind, value, display, person_id?, activity}]}
  GET    /api/cases/{c}/persons/{p}             -> Person (identifiers with basis)
  PUT    /api/cases/{c}/persons/{p}             {name?, notes?, photo_item_id?}
  DELETE /api/cases/{c}/persons/{p}             (status deleted, identifiers detached; undoable)
  POST   /api/cases/{c}/persons/{p}/identifiers {identifiers: [{kind, value}], move?: bool}
  DELETE /api/cases/{c}/persons/{p}/identifiers/{identifier_id}
  POST   /api/cases/{c}/persons/{p}/merge       {person_ids: [..]}   (the others are merged INTO p)
  POST   /api/cases/{c}/persons/{p}/split       {identifier_ids: [..], name}  -> new person
  GET    /api/cases/{c}/persons/{p}/profile     -> profile (persons_profile.py)
  GET    /api/cases/{c}/persons/{p}/comms       ?channel=&page=&page_size=
  GET    /api/cases/{c}/persons/{p}/timeline    ?page=&page_size=
  POST   /api/cases/{c}/persons/{p}/export      {format: docx|pdf|xlsx, timezone?} -> {file, sha256, bytes}

``person_items`` (derived) is rebuilt for the affected persons after every decision; the Analyse search filter
``filters.person = [id, ...]`` (analyser/api/search.py) reads it.
"""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks

from . import persons_graph as G

router = APIRouter()

MAX_NAME = 200
MAX_NOTES = 20000
FIELDS = ("name", "notes", "status", "merged_into", "photo_item_id")
LABEL = ("Examiner work product: the examiner decided which identifiers belong to this person. Suggestions are "
         "investigative aids based on how identifiers were recorded together in the evidence; they are not "
         "evidence that the identifiers belong to one person.")


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


# ============================================================================ read helpers
def person_row(con, pid: int) -> dict | None:
    r = con.execute("SELECT * FROM persons WHERE id=?", (pid,)).fetchone()
    return dict(r) if r else None


def identifiers_of(con, pid: int) -> list[dict]:
    out = []
    for r in con.execute("SELECT * FROM person_identifiers WHERE person_id=? ORDER BY kind, value", (pid,)):
        d = dict(r)
        d["basis"] = jloads(d.get("basis"), None)
        d["kind_label"] = G.KIND_LABEL.get(d["kind"], d["kind"])
        d["key"] = G.nkey(d["kind"], d["value"])
        d["added_at"] = iso(d["added_at"])
        out.append(d)
    return out


def assigned_map(con) -> dict[str, int]:
    """node key -> person id for every identifier attached to an active person."""
    return {G.nkey(k, v): p for k, v, p in con.execute(
        "SELECT pi.kind, pi.value, pi.person_id FROM person_identifiers pi JOIN persons p ON p.id = pi.person_id "
        "WHERE p.status = 'active'")}


def _public(con, p: dict, with_idents: bool = True) -> dict:
    out = dict(p)
    out["created_at"] = iso(p["created_at"])
    out["updated_at"] = iso(p.get("updated_at"))
    if with_idents:
        out["identifiers"] = identifiers_of(con, p["id"])
    return out


def list_persons(con, q: str | None = None, status: str = "active") -> dict:
    w, prm = [], []
    if status and status != "all":
        w.append("p.status = ?")
        prm.append(status)
    rows = [dict(r) for r in con.execute(
        f"SELECT p.*, (SELECT COUNT(*) FROM person_identifiers pi WHERE pi.person_id = p.id) AS n_ident, "
        f"(SELECT COUNT(DISTINCT item_id) FROM person_items x WHERE x.person_id = p.id) AS n_items "
        f"FROM persons p{(' WHERE ' + ' AND '.join(w)) if w else ''} ORDER BY p.name COLLATE NOCASE, p.id", prm)]
    kinds: dict[int, dict] = {}
    for pid, kind, value, disp in con.execute("SELECT person_id, kind, value, display FROM person_identifiers "
                                              "WHERE person_id IS NOT NULL ORDER BY kind, value"):
        kinds.setdefault(pid, {"kinds": {}, "sample": []})
        kinds[pid]["kinds"][kind] = kinds[pid]["kinds"].get(kind, 0) + 1
        if len(kinds[pid]["sample"]) < 4:
            kinds[pid]["sample"].append({"kind": kind, "display": disp or value})
    if q:
        ql = q.strip().casefold()
        nk = G.name_key(q)
        keep = []
        for r in rows:
            ids = " ".join(x["display"] for x in kinds.get(r["id"], {}).get("sample", []))
            if ql in r["name"].casefold() or ql in ids.casefold() or (nk and nk in G.name_key(r["name"])):
                keep.append(r)
                continue
            if con.execute("SELECT 1 FROM person_identifiers WHERE person_id=? AND (value LIKE ? OR display LIKE ?) "
                           "LIMIT 1", (r["id"], f"%{q.strip()}%", f"%{q.strip()}%")).fetchone():
                keep.append(r)
        rows = keep
    counts = {s: n for s, n in con.execute("SELECT status, COUNT(*) FROM persons GROUP BY status")}
    items = []
    for r in rows:
        o = _public(con, r, with_idents=False)
        o.update(kinds.get(r["id"], {"kinds": {}, "sample": []}))
        items.append(o)
    return {"items": items, "counts": counts, "label": LABEL}


# ============================================================================ decisions (primitive operations)
class Tx:
    """Collects the primitive operations of one decision while applying them."""

    def __init__(self, case, actor: str | None):
        self.case, self.con, self.actor = case, case.db, actor
        self.ops: list[dict] = []
        self.touched: set[int] = set()
        self.now = time.time()

    # -- persons
    def new_person(self, name: str, notes: str | None = None) -> int:
        cur = self.con.execute("INSERT INTO persons(name, notes, status, created_at, created_by) VALUES (?,?,?,?,?)",
                               (name, notes, "active", self.now, self.actor))
        pid = cur.lastrowid
        self.ops.append({"op": "person_new", "pid": pid, "name": name})
        self.touched.add(pid)
        return pid

    def set(self, pid: int, field: str, value):
        assert field in FIELDS
        cur = self.con.execute(f"SELECT {field} FROM persons WHERE id=?", (pid,)).fetchone()
        if cur is None:
            _bad(f"Person not found: {pid}", 404)
        if cur[0] == value:
            return
        self.con.execute(f"UPDATE persons SET {field}=?, updated_at=?, updated_by=? WHERE id=?",
                         (value, self.now, self.actor, pid))
        self.ops.append({"op": "person_set", "pid": pid, "field": field, "from": cur[0], "to": value})
        self.touched.add(pid)

    # -- identifiers
    def ident_row(self, kind: str, value: str, display: str | None, source: str, basis) -> int:
        r = self.con.execute("SELECT id FROM person_identifiers WHERE kind=? AND value=?", (kind, value)).fetchone()
        if r:
            if basis is not None:
                self.con.execute("UPDATE person_identifiers SET basis=?, source=? WHERE id=? AND person_id IS NULL",
                                 (json.dumps(basis, ensure_ascii=False), source, r[0]))
            return r[0]
        cur = self.con.execute(
            "INSERT INTO person_identifiers(person_id, kind, value, display, source, basis, added_at, added_by) "
            "VALUES (NULL,?,?,?,?,?,?,?)", (kind, value, display or value, source,
                                            json.dumps(basis, ensure_ascii=False) if basis is not None else None,
                                            self.now, self.actor))
        self.ops.append({"op": "ident_new", "iid": cur.lastrowid, "kind": kind, "value": value})
        return cur.lastrowid

    def assign(self, iid: int, pid: int | None):
        cur = self.con.execute("SELECT person_id, kind, value FROM person_identifiers WHERE id=?", (iid,)).fetchone()
        if cur is None:
            _bad(f"Identifier not found: {iid}", 404)
        if cur[0] == pid:
            return
        self.con.execute("UPDATE person_identifiers SET person_id=?, added_at=?, added_by=? WHERE id=?",
                         (pid, self.now, self.actor, iid))
        self.ops.append({"op": "assign", "iid": iid, "kind": cur[1], "value": cur[2], "from": cur[0], "to": pid})
        for x in (cur[0], pid):
            if x is not None:
                self.touched.add(x)

    # -- rejections
    def reject(self, sig: str, kind: str, detail: dict):
        if self.con.execute("SELECT 1 FROM person_rejections WHERE sig=?", (sig,)).fetchone():
            return
        self.con.execute("INSERT INTO person_rejections(sig, kind, detail, at, actor) VALUES (?,?,?,?,?)",
                         (sig, kind, json.dumps(detail, ensure_ascii=False), self.now, self.actor))
        self.ops.append({"op": "reject", "sig": sig, "kind": kind, "detail": detail})

    def unreject(self, sig: str):
        r = self.con.execute("SELECT kind, detail FROM person_rejections WHERE sig=?", (sig,)).fetchone()
        if not r:
            return
        self.con.execute("DELETE FROM person_rejections WHERE sig=?", (sig,))
        self.ops.append({"op": "unreject", "sig": sig, "kind": r[0], "detail": jloads(r[1], {})})

    # -- commit
    def record(self, action: str, summary: str, evidence=None, undo_of: int | None = None) -> int:
        if not self.ops:
            _bad("Nothing to change")
        cur = self.con.execute(
            "INSERT INTO person_decisions(at, actor, action, summary, ops, evidence, undo_of) VALUES (?,?,?,?,?,?,?)",
            (self.now, self.actor, action, summary, json.dumps(self.ops, ensure_ascii=False),
             json.dumps(evidence, ensure_ascii=False) if evidence is not None else None, undo_of))
        did = cur.lastrowid
        if self.con.execute("SELECT 1 FROM person_rejections WHERE decision_id IS NULL").fetchone():
            self.con.execute("UPDATE person_rejections SET decision_id=? WHERE decision_id IS NULL", (did,))
        self.case.audit(f"persons.{action}", actor=self.actor, target=str(did), detail={
            "decision": did, "summary": summary, "ops": self.ops, "persons": sorted(self.touched),
            **({"evidence": evidence} if evidence is not None else {}), **({"undo_of": undo_of} if undo_of else {})})
        refresh_items(self.con, sorted(self.touched))
        return did


def _inverse(con, op: dict, ops: list[dict]) -> tuple[bool, str]:
    """Check that op is still in effect; returns (ok, reason)."""
    t = op["op"]
    if t == "assign":
        r = con.execute("SELECT person_id FROM person_identifiers WHERE id=?", (op["iid"],)).fetchone()
        return (r is not None and r[0] == op["to"]), f"identifier {op['kind']} {op['value']} has changed since"
    if t == "person_set":
        r = con.execute(f"SELECT {op['field']} FROM persons WHERE id=?", (op["pid"],)).fetchone()
        return (r is not None and r[0] == op["to"]), f"person #{op['pid']} {op['field']} has changed since"
    if t == "person_new":
        r = con.execute("SELECT status FROM persons WHERE id=?", (op["pid"],)).fetchone()
        n = con.execute("SELECT COUNT(*) FROM person_identifiers WHERE person_id=?", (op["pid"],)).fetchone()[0]
        n -= sum(1 for o in ops if o["op"] == "assign" and o.get("to") == op["pid"])
        return (r is not None and r[0] == "active" and n <= 0), \
            f"person #{op['pid']} has identifiers added by a later decision"
    if t == "ident_new":
        return True, ""
    if t == "reject":
        return bool(con.execute("SELECT 1 FROM person_rejections WHERE sig=?", (op["sig"],)).fetchone()), \
            "rejection already removed"
    if t == "unreject":
        return not con.execute("SELECT 1 FROM person_rejections WHERE sig=?", (op["sig"],)).fetchone(), \
            "suggestion was rejected again"
    return False, f"unknown operation {t}"


def undo(case, did: int, actor: str | None) -> int:
    con = case.db
    d = con.execute("SELECT * FROM person_decisions WHERE id=?", (did,)).fetchone()
    if d is None:
        _bad(f"Decision not found: {did}", 404)
    if d["undone_at"]:
        _bad(f"Decision #{did} has already been undone", 409)
    ops = jloads(d["ops"], []) or []
    tx = Tx(case, actor)
    # pre-check: every op must still be in effect, otherwise a later decision changed the same rows.
    for op in reversed(ops):
        ok, why = _inverse(con, op, ops)
        if not ok:
            _bad(f"Cannot undo decision #{did}: {why}. Undo the later decision first.", 409)
    for op in reversed(ops):
        t = op["op"]
        if t == "assign":
            tx.assign(op["iid"], op["from"])
        elif t == "person_set":
            tx.set(op["pid"], op["field"], op["from"])
        elif t == "person_new":
            tx.set(op["pid"], "status", "deleted")
        elif t == "reject":
            tx.unreject(op["sig"])
        elif t == "unreject":
            tx.reject(op["sig"], op["kind"], op.get("detail") or {})
        # ident_new: the row is kept (harmless, unattached; it keeps its basis for history)
    if not tx.ops:
        tx.ops.append({"op": "noop", "undo_of": did})
    new = tx.record("undo", f"Undo #{did}: {d['summary']}", undo_of=did)
    con.execute("UPDATE person_decisions SET undone_at=?, undone_by=? WHERE id=?", (tx.now, actor, did))
    return new


def decisions(con, limit: int = 200, pid: int | None = None) -> list[dict]:
    rows = [dict(r) for r in con.execute("SELECT * FROM person_decisions ORDER BY id DESC LIMIT ?",
                                         (max(1, min(5000, limit)) if pid is None else 5000,))]
    out = []
    for r in rows:
        ops = jloads(r["ops"], []) or []
        if pid is not None and not any(pid in (o.get("pid"), o.get("from"), o.get("to")) for o in ops):
            continue
        r["ops"] = ops
        r["evidence"] = jloads(r.get("evidence"), None)
        r["at"] = iso(r["at"])
        r["undone_at"] = iso(r.get("undone_at"))
        out.append(r)
        if len(out) >= limit:
            break
    return out


# ============================================================================ identifier input
def parse_identifiers(con, items) -> list[tuple[str, str, str]]:
    if not isinstance(items, list):
        _bad("identifiers must be a list")
    out = []
    for x in items:
        if isinstance(x, str):
            kind, _, value = x.partition(":")
        elif isinstance(x, dict):
            kind, value = str(x.get("kind") or ""), x.get("value")
        else:
            _bad("identifier must be {kind, value}")
        if kind not in G.KINDS:
            _bad(f"Unknown identifier kind: {kind}")
        r = G.norm_value(kind, value)
        if not r:
            _bad(f"Not a valid {G.KIND_LABEL.get(kind, kind)}: {value}")
        disp = r[1]
        if kind == "device":
            ev = con.execute("SELECT e.label, c.name FROM evidence e LEFT JOIN custodians c ON c.id = e.custodian_id "
                             "WHERE e.id=?", (int(r[0]),)).fetchone()
            if not ev:
                _bad(f"No evidence with id {r[0]}")
            disp = f"{ev[0]} (evidence {r[0]}" + (f", {ev[1]})" if ev[1] else ")")
        out.append((kind, r[0], disp))
    return list(dict.fromkeys(out))


def attach(tx: Tx, pid: int, idents: list[tuple[str, str, str]], move: bool, source: str = "examiner",
           basis_for=None) -> list[str]:
    """Attach identifiers to pid; an identifier held by another ACTIVE person needs move=True."""
    moved = []
    for kind, value, disp in idents:
        r = tx.con.execute("SELECT pi.person_id, p.name, p.status FROM person_identifiers pi LEFT JOIN persons p "
                           "ON p.id = pi.person_id WHERE pi.kind=? AND pi.value=?", (kind, value)).fetchone()
        if r and r[0] is not None and r[0] != pid and r[2] == "active":
            if not move:
                _bad(f"{G.KIND_LABEL.get(kind, kind)} {disp} already belongs to person #{r[0]} ({r[1]}). Merge the "
                     f"two persons, or move the identifier explicitly.", 409)
            moved.append(f"{kind}:{value}")
        basis = basis_for(kind, value) if basis_for else None
        iid = tx.ident_row(kind, value, disp, source, basis)
        tx.assign(iid, pid)
    return moved


# ============================================================================ suggestions
_sug_cache: dict[str, tuple[tuple, list]] = {}


def suggestions(con, min_conf: float = G.DEFAULT_MIN_CONF, typ: str | None = None, q: str | None = None) -> dict:
    g = G.graph(con)
    db = con.execute("PRAGMA database_list").fetchone()[2] or str(id(con))
    ver = (G._version(con), con.execute("SELECT MAX(id), COUNT(*) FROM person_decisions").fetchone()[:], min_conf, id(g))
    hit = _sug_cache.get(db)
    if hit and hit[0] == ver:
        out = list(hit[1])
    else:
        out = _all_suggestions(con, g, min_conf)
        _sug_cache[db] = (ver, out)
        out = list(out)
    if typ:
        out = [s for s in out if s["type"] == typ]
    if q:
        ql = q.casefold()
        out = [s for s in out if ql in (s["title"] or "").casefold() or any(
            ql in (i["display"] or "").casefold() or ql in i["value"] for i in s["identifiers"]) or any(
            ql in a["name"].casefold() for a in s["aliases"])]
    counts: dict[str, int] = {}
    for s in out:
        counts[s["type"]] = counts.get(s["type"], 0) + 1
    return {"items": out, "counts": counts, "records": g.records, "identifiers": len(g.nodes),
            "params": {"min_conf": min_conf, "engine_version": G.VERSION, "confidence": G.CONF,
                       "shared_names": G.SHARED_NAMES, "name_match_conf": G.NAME_MATCH_CONF},
            "label": "Suggestions are investigative aids: identifiers recorded together in the evidence. Check the "
                     "linked records before accepting. Name similarity alone is never enough to merge."}


def _all_suggestions(con, g, min_conf: float) -> list[dict]:
    assigned = assigned_map(con)
    pnames = {r[0]: r[1] for r in con.execute("SELECT id, name FROM persons WHERE status='active'")}
    rejected = {r[0] for r in con.execute("SELECT sig FROM person_rejections WHERE kind='suggestion'")}
    out = []
    for members in G.clusters(g, min_conf):
        persons = sorted({assigned[k] for k in members if k in assigned})
        free = [k for k in members if k not in assigned]
        if not free and len(persons) <= 1:
            continue                                           # fully resolved
        span = G.spanning_edges(g, members, min_conf)
        conf = min((e["conf"] for _, _, e in span), default=0.0)
        if len(persons) >= 2:
            kind = "merge"
            sig = G.sig_of("merge", *persons, *sorted(members))
            title = "Merge " + " and ".join(f"#{p} {pnames.get(p, '')}".strip() for p in persons)
        elif persons:
            kind = "add"
            sig = G.sig_of("add", persons[0], *free)
            title = f"Add {len(free)} identifier{'s' if len(free) != 1 else ''} to #{persons[0]} {pnames.get(persons[0], '')}"
        else:
            kind = "new"
            sig = G.sig_of("new", *members)
            title = None
        if sig in rejected:
            continue
        aliases = G.top_aliases(g, members)
        name = aliases[0]["name"] if aliases else None
        if kind == "new":
            first = next((g.nodes[k]["display"] for k in members if not k.startswith("device:") and k in g.nodes), members[0])
            title = f"New person: {name or first}"
        out.append({
            "sig": sig, "type": kind, "title": title, "proposed_name": name, "confidence": conf,
            "strength": G.strength(conf), "persons": [{"id": p, "name": pnames.get(p)} for p in persons],
            "identifiers": [G.node_public(g, k, assigned) for k in members], "new_keys": free,
            "aliases": aliases, "links": [G.edge_public(g, a, b, e) for a, b, e in span],
            "activity": sum(g.activity.get(k, 0) for k in members),
            "explain": _explain(g, span)})
    out += _name_matches(con, g, assigned, pnames, rejected)
    order = {"merge": 0, "add": 1, "new": 2, "name": 3}
    out.sort(key=lambda s: (order[s["type"]], -s["confidence"], -s["activity"], s["sig"]))
    return out


def _explain(g, span) -> list[str]:
    out = []
    for a, b, e in span:
        na, nb = G.node_public(g, a), G.node_public(g, b)
        out.append(f"{na['kind_label']} {na['display']} ↔ {nb['kind_label']} {nb['display']}: "
                   f"{'; '.join(G.BASIS_LABEL[x] for x in e['bases'])} — {len(e['sources'])} record(s), "
                   f"confidence {e['conf']:.2f}")
    return out


def _name_matches(con, g, assigned, pnames, rejected) -> list[dict]:
    """Weak hints: two ACTIVE persons whose name or aliases have the same spelling-tolerant key."""
    keys: dict[int, set] = {}
    for pid, name in pnames.items():
        ks = {G.name_key(name)}
        mine = [k for k, p in assigned.items() if p == pid]
        for a in G.top_aliases(g, mine, 5):
            ks.add(G.name_key(a["name"]))
        keys[pid] = {k for k in ks if k and len(k) >= 3}
    by_key: dict[str, list[int]] = {}
    for pid, ks in keys.items():
        for k in ks:
            by_key.setdefault(k, []).append(pid)
    seen, out = set(), []
    for k, pids in sorted(by_key.items()):
        if len(pids) < 2 or len(pids) > 6:
            continue
        for i, a in enumerate(sorted(pids)):
            for b in sorted(pids)[i + 1:]:
                sig = G.sig_of("name", a, b)
                if (a, b) in seen or sig in rejected:
                    continue
                seen.add((a, b))
                out.append({"sig": sig, "type": "name", "title": f"Possible match (names only): #{a} {pnames[a]} / "
                                                                  f"#{b} {pnames[b]}",
                            "proposed_name": None, "confidence": G.NAME_MATCH_CONF, "strength": "weak",
                            "persons": [{"id": a, "name": pnames[a]}, {"id": b, "name": pnames[b]}],
                            "identifiers": [], "new_keys": [], "aliases": [], "links": [], "activity": 0,
                            "explain": [f"Names / aliases have the same spelling-tolerant key '{k}'. Names alone do "
                                        f"not show that these are the same person: merge only on other evidence."]})
    return out


def accept(case, sig: str, actor: str | None, name: str | None = None, min_conf: float = G.DEFAULT_MIN_CONF,
           keys: list[str] | None = None) -> tuple[int, int | None]:
    con = case.db
    s = next((x for x in suggestions(con, min_conf)["items"] if x["sig"] == sig), None)
    if s is None:
        _bad("This suggestion no longer exists (the data or the persons changed). Reload the suggestions.", 409)
    if s["type"] == "name":
        _bad("A name-only match cannot be accepted as a merge. Open both persons and merge them explicitly if other "
             "evidence shows they are the same person.", 409)
    g = G.graph(con)
    evidence = {"sig": sig, "type": s["type"], "confidence": s["confidence"], "explain": s["explain"],
                "links": [{k: lk[k] for k in ("a", "b", "conf", "bases", "sources")} for lk in s["links"]],
                "params": {"min_conf": min_conf, "engine_version": G.VERSION}}
    linkinfo: dict[str, list] = {}
    for lk in s["links"]:
        for k in (lk["a"], lk["b"]):
            linkinfo.setdefault(k, []).append({"with": lk["b"] if k == lk["a"] else lk["a"], "conf": lk["conf"],
                                               "bases": lk["bases"], "explain": lk["explain"][:3]})

    def basis_for(kind, value):
        return {"suggestion": sig, "links": linkinfo.get(G.nkey(kind, value), [])}
    tx = Tx(case, actor)
    free = [k for k in s["new_keys"] if keys is None or k in keys]
    idents = [(G.split_key(k)[0], G.split_key(k)[1], (g.nodes.get(k) or {}).get("display") or G.split_key(k)[1])
              for k in free]
    if s["type"] == "new":
        nm = " ".join(str(name or s["proposed_name"] or (idents[0][2] if idents else "Unnamed person")).split())[:MAX_NAME]
        pid = tx.new_person(nm)
        attach(tx, pid, idents, move=False, source="suggestion", basis_for=basis_for)
        did = tx.record("create", f"Created person #{pid} {nm} from a suggestion ({len(idents)} identifiers)", evidence)
        return did, pid
    if s["type"] == "add":
        pid = s["persons"][0]["id"]
        attach(tx, pid, idents, move=False, source="suggestion", basis_for=basis_for)
        did = tx.record("attach", f"Added {len(idents)} identifier(s) to person #{pid} from a suggestion", evidence)
        return did, pid
    target = s["persons"][0]["id"]
    others = [p["id"] for p in s["persons"][1:]]
    _merge_ops(tx, target, others)
    attach(tx, target, idents, move=False, source="suggestion", basis_for=basis_for)
    did = tx.record("merge", f"Merged {', '.join('#' + str(o) for o in others)} into #{target} from a suggestion",
                    evidence)
    return did, target


def _merge_ops(tx: Tx, target: int, others: list[int]):
    t = person_row(tx.con, target)
    if not t or t["status"] != "active":
        _bad(f"Person #{target} is not active", 409)
    for o in others:
        if o == target:
            continue
        p = person_row(tx.con, o)
        if not p or p["status"] != "active":
            _bad(f"Person #{o} is not active", 409)
        for (iid,) in tx.con.execute("SELECT id FROM person_identifiers WHERE person_id=? ORDER BY id", (o,)).fetchall():
            tx.assign(iid, target)
        tx.set(o, "status", "merged")
        tx.set(o, "merged_into", target)


# ============================================================================ derived person_items
def person_context(con, pid: int) -> dict:
    """Identifiers of a person resolved against the case: comms keys, devices, entity ids, names."""
    idents = [(r[0], r[1], r[2]) for r in con.execute(
        "SELECT kind, value, display FROM person_identifiers WHERE person_id=?", (pid,))]
    keys, names, devices, custodians = set(), set(), set(), set()
    ent_ids: set[int] = set()
    for kind, value, disp in idents:
        keys.update(G.comm_keys(kind, value))
        if kind == "device":
            devices.add(int(value))
        elif kind == "custodian":
            custodians.add(value)
        elif kind == "name":
            names.add(disp or value)
    if custodians:
        for (ev,) in con.execute(f"SELECT e.id FROM evidence e JOIN custodians c ON c.id = e.custodian_id WHERE c.name "
                                 f"IN ({qmarks(len(custodians))})", sorted(custodians)):
            devices.add(ev)
    # entity ids
    for kind, value, _ in idents:
        et = G.ENTITY_KIND.get(kind) or ("phone" if kind == "whatsapp" else None)
        if not et:
            continue
        if kind == "whatsapp":
            p = G.norm_phone("+" + value)
            vals = [p] if p else []
        elif kind == "imei":
            vals = []
            ent_ids.update(r[0] for r in con.execute(
                "SELECT id FROM entities WHERE type='imei' AND substr(value, 1, 14) = ?", (value,)))
        elif kind == "email":
            vals = []
            local, _, dom = value.partition("@")
            if dom == "gmail.com":
                for eid, v in con.execute("SELECT id, value FROM entities WHERE type='email' AND (value LIKE ? OR "
                                          "value LIKE ?)", ("%@gmail.com", "%@googlemail.com")):
                    if G.norm_email(v) == value:
                        ent_ids.add(eid)
            else:
                vals = [value]
        else:
            vals = [value]
        for v in vals:
            r = con.execute("SELECT id FROM entities WHERE type=? AND value=?", (et, v)).fetchone()
            if r:
                ent_ids.add(r[0])
    # raw strings that normalise to a Gmail address (dots / +tag / googlemail variants) as stored in comms / emails
    raw_emails = {v for k, v, _ in idents if k == "email"}
    for kind, value, _ in idents:
        if kind == "email" and value.endswith("@gmail.com"):
            for pat in ("%@gmail.com", "%@googlemail.com"):
                for (x,) in con.execute("SELECT sender FROM comms WHERE sender LIKE ? UNION SELECT recipient FROM comms "
                                        "WHERE recipient LIKE ? UNION SELECT from_addr FROM emails WHERE from_addr LIKE ?",
                                        (pat, pat, pat)):
                    if x and G.norm_email(x) == value:
                        raw_emails.add(x)
    keys |= raw_emails
    return {"idents": idents, "keys": sorted(keys), "names": sorted(names), "devices": sorted(devices),
            "entity_ids": sorted(ent_ids), "emails": sorted(raw_emails)}


def comms_where(ctx: dict, alias: str = "c") -> tuple[str, list]:
    """SQL condition over comms rows that involve the person (as a party, or as '(device owner)' of an owned device)."""
    parts, prm = [], []
    if ctx["keys"]:
        ks = ctx["keys"]
        parts.append(f"{alias}.sender IN ({qmarks(len(ks))}) OR {alias}.recipient IN ({qmarks(len(ks))})")
        prm += ks + ks
    if ctx["names"]:
        ns = [n.casefold() for n in ctx["names"]]
        parts.append(f"lower({alias}.sender) IN ({qmarks(len(ns))}) OR lower({alias}.recipient) IN ({qmarks(len(ns))})")
        prm += ns + ns
    if ctx["devices"]:
        ds = ctx["devices"]
        parts.append(f"(({alias}.sender = '(device owner)' OR {alias}.recipient = '(device owner)') AND {alias}.item_id IN "
                     f"(SELECT id FROM items WHERE evidence_id IN ({qmarks(len(ds))})))")
        prm += ds
    if not parts:
        return "0", []
    return "(" + " OR ".join(f"({p})" for p in parts) + ")", prm


def refresh_items(con, pids: list[int]):
    for pid in pids:
        con.execute("DELETE FROM person_items WHERE person_id=?", (pid,))
        p = person_row(con, pid)
        if not p or p["status"] != "active":
            continue
        ctx = person_context(con, pid)
        for part in chunks(ctx["entity_ids"]):
            con.execute(f"INSERT OR IGNORE INTO person_items(person_id, item_id, via) SELECT ?, item_id, 'identifier' "
                        f"FROM entity_hits WHERE entity_id IN ({qmarks(len(part))})", [pid, *part])
        w, prm = comms_where(ctx)
        if prm:
            con.execute(f"INSERT OR IGNORE INTO person_items(person_id, item_id, via) SELECT DISTINCT ?, c.item_id, "
                        f"'comms' FROM comms c WHERE c.item_id IS NOT NULL AND {w}", [pid, *prm])
        em = ctx["emails"]
        if em:
            con.execute(f"INSERT OR IGNORE INTO person_items(person_id, item_id, via) SELECT ?, item_id, 'email' "
                        f"FROM emails WHERE from_addr IN ({qmarks(len(em))})", [pid, *em])


def rebuild_all(con) -> int:
    pids = [r[0] for r in con.execute("SELECT id FROM persons WHERE status='active'")]
    con.execute("DELETE FROM person_items")
    refresh_items(con, pids)
    return len(pids)


def on_ingest_finalise(case, actor):
    """New evidence can reach existing persons: rebuild the derived person_items (no decisions are made)."""
    con = case.db
    try:
        if con.execute("SELECT 1 FROM persons WHERE status='active' LIMIT 1").fetchone():
            n = rebuild_all(con)
            con.commit()
            return {"persons": n}
    except Exception:  # noqa: BLE001 - never break ingest finalise
        return None
    return None


# ============================================================================ endpoints
def _name(v) -> str:
    s = " ".join(str(v or "").split())
    if not s:
        _bad("name is required")
    if len(s) > MAX_NAME:
        _bad(f"name is too long (max {MAX_NAME} characters)")
    return s


def _one(con, pid: int) -> dict:
    p = person_row(con, pid)
    if p is None:
        _bad(f"Person not found: {pid}", 404)
    out = _public(con, p)
    if p["status"] == "merged" and p.get("merged_into"):
        m = person_row(con, p["merged_into"])
        out["merged_into_name"] = m["name"] if m else None
    out["label"] = LABEL
    return out


def _active(con, pid: int) -> dict:
    p = person_row(con, pid)
    if p is None:
        _bad(f"Person not found: {pid}", 404)
    if p["status"] != "active":
        _bad(f"Person #{pid} is {p['status']} — undo that decision first", 409)
    return p


@router.get("/cases/{c}/persons")
def get_persons(c: str, request: Request, q: str | None = None, status: str = "active"):
    with state_of(request).ro(c) as case:
        return list_persons(case.db, q, status)


@router.post("/cases/{c}/persons")
def create_person(c: str, request: Request, body: dict = Body(...)):
    body = body or {}
    st = state_of(request)
    with st.rw(c) as case:
        con = case.db
        name = _name(body.get("name"))
        notes = body.get("notes")
        if notes is not None and len(str(notes)) > MAX_NOTES:
            _bad("notes are too long")
        idents = parse_identifiers(con, body.get("identifiers") or [])
        tx = Tx(case, actor_of(request))
        pid = tx.new_person(name, notes)
        moved = attach(tx, pid, idents, bool(body.get("move")))
        tx.record("create", f"Created person #{pid} {name}" + (f" with {len(idents)} identifier(s)" if idents else "")
                  + (f" (moved: {', '.join(moved)})" if moved else ""))
        con.commit()
        return _one(con, pid)


@router.get("/cases/{c}/persons/suggestions")
def get_suggestions(c: str, request: Request, min_conf: float = G.DEFAULT_MIN_CONF, type: str | None = None,  # noqa: A002
                    q: str | None = None, page: int = 1, page_size: int = 50):
    if not 0.3 <= min_conf <= 0.99:
        _bad("min_conf must be between 0.3 and 0.99")
    with state_of(request).ro(c) as case:
        res = suggestions(case.db, min_conf, type or None, q)
    page_size = max(1, min(500, page_size))
    page = max(1, page)
    res["total"] = len(res["items"])
    res["items"] = res["items"][(page - 1) * page_size: page * page_size]
    res["page"], res["page_size"] = page, page_size
    return res


@router.post("/cases/{c}/persons/suggestions/accept")
def accept_suggestion(c: str, request: Request, body: dict = Body(...)):
    body = body or {}
    sig = str(body.get("sig") or "")
    if not sig:
        _bad("sig is required")
    keys = body.get("keys")
    if keys is not None and not isinstance(keys, list):
        _bad("keys must be a list")
    st = state_of(request)
    with st.rw(c) as case:
        did, pid = accept(case, sig, actor_of(request), body.get("name"), float(body.get("min_conf") or G.DEFAULT_MIN_CONF),
                          keys)
        case.db.commit()
        return {"decision": did, "person": _one(case.db, pid) if pid else None}


@router.post("/cases/{c}/persons/suggestions/reject")
def reject_suggestion(c: str, request: Request, body: dict = Body(...)):
    body = body or {}
    st = state_of(request)
    with st.rw(c) as case:
        tx = Tx(case, actor_of(request))
        if body.get("pair"):
            pr = body["pair"]
            if not (isinstance(pr, list) and len(pr) == 2 and all(isinstance(x, str) and ":" in x for x in pr)):
                _bad("pair must be two identifier keys")
            a, b = sorted(pr)
            tx.reject(f"pair:{a}|{b}", "pair", {"a": a, "b": b, "reason": body.get("reason")})
            did = tx.record("reject", f"Rejected the link {a} ↔ {b}", {"pair": [a, b], "reason": body.get("reason")})
        else:
            sig = str(body.get("sig") or "")
            if not sig:
                _bad("sig or pair is required")
            tx.reject(sig, "suggestion", {"title": body.get("title"), "reason": body.get("reason")})
            did = tx.record("reject", f"Rejected suggestion: {body.get('title') or sig}",
                            {"sig": sig, "reason": body.get("reason")})
        return {"decision": did}


@router.get("/cases/{c}/persons/decisions")
def get_decisions(c: str, request: Request, limit: int = 200, person: int | None = None):
    with state_of(request).ro(c) as case:
        return {"items": decisions(case.db, limit, person)}


@router.post("/cases/{c}/persons/decisions/{did}/undo")
def undo_decision(c: str, did: int, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        return {"decision": undo(case, did, actor_of(request))}


@router.get("/cases/{c}/persons/lookup")
def lookup(c: str, request: Request, q: str = "", limit: int = 30):
    """Identifier candidates for the 'add identifier' box: graph nodes + entity values matching q."""
    q = (q or "").strip()
    if len(q) < 2:
        return {"matches": []}
    with state_of(request).ro(c) as case:
        con = case.db
        g = G.graph(con)
        assigned = assigned_map(con)
        ql = q.casefold()
        digits = "".join(ch for ch in q if ch.isdigit())
        hits = []
        for k, n in g.nodes.items():
            if ql in k.casefold() or ql in (n["display"] or "").casefold() or (len(digits) >= 5 and digits in k):
                hits.append(k)
        for k in list(g.aliases):
            if any(ql in nm.casefold() for nm in g.aliases[k]):
                hits.append(k)
        hits = sorted(set(hits), key=lambda k: (-g.activity.get(k, 0), k))[:max(1, min(200, limit))]
        out = []
        for k in hits:
            o = G.node_public(g, k, assigned)
            o["aliases"] = [a["name"] for a in G.top_aliases(g, [k], 3)]
            out.append(o)
        guess = G.classify(q)
        return {"matches": out, "parsed": {"kind": guess[0], "value": guess[1]} if guess else None}


@router.get("/cases/{c}/persons/{pid}")
def get_person(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        return _one(case.db, pid)


@router.put("/cases/{c}/persons/{pid}")
def update_person(c: str, pid: int, request: Request, body: dict = Body(...)):
    body = body or {}
    st = state_of(request)
    with st.rw(c) as case:
        con = case.db
        _active(con, pid)
        tx = Tx(case, actor_of(request))
        changed = []
        if "name" in body:
            tx.set(pid, "name", _name(body["name"]))
            changed.append("name")
        if "notes" in body:
            n = body["notes"]
            if n is not None and len(str(n)) > MAX_NOTES:
                _bad("notes are too long")
            tx.set(pid, "notes", (str(n) if n else None))
            changed.append("notes")
        if "photo_item_id" in body:
            v = body["photo_item_id"]
            if v is not None:
                v = int(v)
                if not con.execute("SELECT 1 FROM items WHERE id=?", (v,)).fetchone():
                    _bad(f"Item not found: {v}")
            tx.set(pid, "photo_item_id", v)
            changed.append("photo")
        if not tx.ops:
            return _one(con, pid)
        tx.record("update", f"Updated person #{pid} ({', '.join(changed)})")
        con.commit()
        return _one(con, pid)


@router.delete("/cases/{c}/persons/{pid}")
def delete_person(c: str, pid: int, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        con = case.db
        p = _active(con, pid)
        tx = Tx(case, actor_of(request))
        for (iid,) in con.execute("SELECT id FROM person_identifiers WHERE person_id=?", (pid,)).fetchall():
            tx.assign(iid, None)
        tx.set(pid, "status", "deleted")
        did = tx.record("delete", f"Deleted person #{pid} {p['name']} (identifiers detached)")
        return {"deleted": pid, "decision": did}


@router.post("/cases/{c}/persons/{pid}/identifiers")
def add_identifiers(c: str, pid: int, request: Request, body: dict = Body(...)):
    body = body or {}
    st = state_of(request)
    with st.rw(c) as case:
        con = case.db
        _active(con, pid)
        idents = parse_identifiers(con, body.get("identifiers") or [])
        if not idents:
            _bad("identifiers is required")
        tx = Tx(case, actor_of(request))
        moved = attach(tx, pid, idents, bool(body.get("move")))
        if not tx.ops:
            _bad("These identifiers already belong to this person", 409)
        tx.record("attach", f"Added {', '.join(f'{k} {d}' for k, _v, d in idents)} to person #{pid}"
                  + (f" (moved from another person: {', '.join(moved)})" if moved else ""))
        con.commit()
        return _one(con, pid)


@router.delete("/cases/{c}/persons/{pid}/identifiers/{iid}")
def remove_identifier(c: str, pid: int, iid: int, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        con = case.db
        _active(con, pid)
        r = con.execute("SELECT kind, display FROM person_identifiers WHERE id=? AND person_id=?", (iid, pid)).fetchone()
        if not r:
            _bad("Identifier not attached to this person", 404)
        tx = Tx(case, actor_of(request))
        tx.assign(iid, None)
        tx.record("detach", f"Removed {r[0]} {r[1]} from person #{pid}")
        con.commit()
        return _one(con, pid)


@router.post("/cases/{c}/persons/{pid}/merge")
def merge(c: str, pid: int, request: Request, body: dict = Body(...)):
    others = [int(x) for x in (body or {}).get("person_ids") or []]
    others = [o for o in dict.fromkeys(others) if o != pid]
    if not others:
        _bad("person_ids is required")
    st = state_of(request)
    with st.rw(c) as case:
        con = case.db
        tx = Tx(case, actor_of(request))
        _merge_ops(tx, pid, others)
        tx.record("merge", f"Merged {', '.join('#' + str(o) for o in others)} into #{pid}",
                  {"reason": (body or {}).get("reason")} if (body or {}).get("reason") else None)
        con.commit()
        return _one(con, pid)


@router.post("/cases/{c}/persons/{pid}/split")
def split(c: str, pid: int, request: Request, body: dict = Body(...)):
    body = body or {}
    ids = [int(x) for x in body.get("identifier_ids") or []]
    if not ids:
        _bad("identifier_ids is required")
    st = state_of(request)
    with st.rw(c) as case:
        con = case.db
        _active(con, pid)
        have = {r[0] for r in con.execute(
            f"SELECT id FROM person_identifiers WHERE person_id=? AND id IN ({qmarks(len(ids))})", [pid, *ids])}
        if have != set(ids):
            _bad("Every identifier must belong to this person")
        name = _name(body.get("name"))
        tx = Tx(case, actor_of(request))
        new = tx.new_person(name)
        for iid in sorted(have):
            tx.assign(iid, new)
        tx.record("split", f"Split {len(have)} identifier(s) from #{pid} into new person #{new} {name}",
                  {"reason": body.get("reason")} if body.get("reason") else None)
        con.commit()
        return _one(con, new)


@router.get("/cases/{c}/persons/{pid}/profile")
def profile(c: str, pid: int, request: Request):
    from . import persons_profile as PP
    st = state_of(request)
    path = st.case_path(c)
    with st.ro(c) as case:
        return PP.build_profile(case.db, pid, st=st, path=path, case_id=c)


@router.get("/cases/{c}/persons/{pid}/comms")
def person_comms(c: str, pid: int, request: Request, channel: str | None = None, page: int = 1, page_size: int = 100):
    from . import persons_profile as PP
    with state_of(request).ro(c) as case:
        return PP.comms_page(case.db, pid, channel, max(1, page), max(1, min(1000, page_size)))


@router.get("/cases/{c}/persons/{pid}/timeline")
def person_timeline(c: str, pid: int, request: Request, page: int = 1, page_size: int = 200):
    from . import persons_profile as PP
    with state_of(request).ro(c) as case:
        ev = PP.timeline(case.db, pid)
    page, page_size = max(1, page), max(1, min(2000, page_size))
    return {"total": len(ev), "page": page, "page_size": page_size,
            "items": ev[(page - 1) * page_size: page * page_size]}


@router.post("/cases/{c}/persons/{pid}/export")
def export_profile(c: str, pid: int, request: Request, body: dict = Body(default={})):
    from . import persons_profile as PP
    body = body or {}
    st = state_of(request)
    path = st.case_path(c)
    with st.rw(c) as case:
        return PP.export(case, pid, str(body.get("format") or "docx").lower(), actor_of(request),
                         body.get("timezone"), st=st, path=path, case_id=c)
