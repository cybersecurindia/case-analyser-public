"""Connections graph around an item, an entity or a person (docs/FEATURES_B1.md §2).

GET /api/cases/{c}/connections?item_id=|entity_id=|identity=&depth=1|2&limit=150
 -> {nodes: [{id, kind, ref_id, label, category?, type?, count?}], edges: [{source, target, kind, weight}],
     truncated}

Node ids: "item:<id>", "entity:<id>", "person:<canonical id>" (canonical id = identity resolution's canonical
identifier, the same id /graph uses; `identity=` accepts any raw identifier, alias or canonical id).
Edges (direction is meaningful for contains / attachment / mentions / sent / received):
  contains   container -> item (nearest non-folder ancestor; transitive through folders)
  attachment e-mail -> attachment / embedded item
  mentions   item -> entity (weight = occurrences in the item)
  sent       person -> item (weight = messages sent in that item)
  received   item -> person (weight = messages received in that item)
  same_hash, thread, near_dup   item <-> item (weight 1)
Breadth-first from the root; per node at most PER_RELATION neighbours per relation (ITEMS_PER_HUB items for an
entity / person); `truncated` is true if any relation was capped or the node limit was reached. All orderings have
an id tie-breaker, so the same case data always gives the same graph.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from analyser.api.routes.analytics import node_type as _node_type
from analyser.api.state import state_of
from analyser.api.util import chunks, jloads, qmarks

from .findings import snapshot
from .linking import identities

router = APIRouter()

PER_RELATION = 25
ITEMS_PER_HUB = 50
MAX_LIMIT = 1000
_ETYPE_ORDER = ("iban", "card", "btc", "eth", "phone", "email", "url", "ip", "person", "domain")
_ETYPE_SQL = "CASE e.type " + " ".join(f"WHEN '{t}' THEN {i}" for i, t in enumerate(_ETYPE_ORDER)) + " ELSE 99 END"
_UNDIRECTED = {"same_hash", "thread", "near_dup"}
_ITEM_SEL = ("SELECT i.id, i.name, i.category, em.item_id IS NOT NULL, em.subject FROM items i "
             "LEFT JOIN emails em ON em.item_id = i.id")


class _Graph:
    def __init__(self, limit: int):
        self.limit = limit
        self.nodes: dict[str, dict] = {}
        self.edges: dict[tuple, dict] = {}
        self.truncated = False
        self.people: dict[int, dict[str, list[int]]] = {}   # item id -> {canonical id: [sent, received]}

    @property
    def full(self) -> bool:
        return len(self.nodes) >= self.limit

    def node(self, nid: str, fields: dict) -> bool:
        """True if the node is (now) in the graph."""
        if nid in self.nodes:
            return True
        if self.full:
            self.truncated = True
            return False
        self.nodes[nid] = {"id": nid, **fields}
        return True

    def edge(self, source: str, target: str, kind: str, weight: int = 1):
        if source == target or source not in self.nodes or target not in self.nodes:
            return
        key = (kind, *sorted((source, target))) if kind in _UNDIRECTED else (kind, source, target)
        if key not in self.edges:
            self.edges[key] = {"source": source, "target": target, "kind": kind, "weight": int(weight or 1)}


def _item_fields(row) -> dict:
    iid, name, cat, is_email, subj = row
    return {"kind": "item", "ref_id": iid, "label": (subj or name) if is_email else name,
            "category": cat or "Unknown"}


def _capped(rows: list, cap: int, g: _Graph) -> list:
    if len(rows) > cap:
        g.truncated = True
        return rows[:cap]
    return rows


# ------------------------------------------------------------------ expansions -> [(node_id, fields, edge)]
def _expand_item(con, idt, iid: int, g: _Graph) -> list[tuple]:
    me = f"item:{iid}"
    out = []
    is_email = con.execute("SELECT 1 FROM emails WHERE item_id=?", (iid,)).fetchone() is not None
    is_dir = (con.execute("SELECT is_dir FROM items WHERE id=?", (iid,)).fetchone() or [0])[0]
    # nearest non-folder ancestor
    anc = con.execute(
        "WITH RECURSIVE anc(id, lvl) AS (SELECT parent_id, 1 FROM items WHERE id = ? AND parent_id IS NOT NULL "
        " UNION ALL SELECT i.parent_id, anc.lvl + 1 FROM items i JOIN anc ON i.id = anc.id "
        " WHERE i.parent_id IS NOT NULL AND anc.lvl < 500) "
        "SELECT i.id, i.name, i.category, em.item_id IS NOT NULL, em.subject FROM anc CROSS JOIN items i "
        "ON i.id = anc.id LEFT JOIN emails em ON em.item_id = i.id WHERE i.is_dir = 0 ORDER BY anc.lvl LIMIT 1",
        (iid,)).fetchone()
    if anc is not None:
        nid = f"item:{anc[0]}"
        out.append((nid, _item_fields(anc), (nid, me, "attachment" if anc[3] else "contains", 1)))
    # children
    kids = con.execute(f"{_ITEM_SEL} WHERE i.parent_id = ? {'' if is_dir else 'AND i.is_dir = 0'} ORDER BY i.id "
                       f"LIMIT ?", (iid, PER_RELATION + 1)).fetchall()
    for r in _capped(kids, PER_RELATION, g):
        nid = f"item:{r[0]}"
        out.append((nid, _item_fields(r), (me, nid, "attachment" if is_email else "contains", 1)))
    # entities
    ents = con.execute(f"SELECT e.id, e.type, e.value, e.display, h.count FROM entity_hits h JOIN entities e "
                       f"ON e.id = h.entity_id WHERE h.item_id = ? ORDER BY {_ETYPE_SQL}, h.count DESC, e.id LIMIT ?",
                       (iid, PER_RELATION + 1)).fetchall()
    for eid, et, ev, ed, n in _capped(ents, PER_RELATION, g):
        nid = f"entity:{eid}"
        out.append((nid, {"kind": "entity", "ref_id": eid, "label": ed or ev, "type": et}, (me, nid, "mentions", n)))
    # participants
    for canon, sent, recv in _item_people(con, idt, iid, g):
        nid = f"person:{canon}"
        fields = {"kind": "person", "ref_id": canon, "label": idt.labels.get(canon, canon), "type": _node_type(canon)}
        if sent:
            out.append((nid, fields, (nid, me, "sent", sent)))
        if recv:
            out.append((nid, fields, (me, nid, "received", recv)))
    # same hash / thread / near-duplicate
    r = con.execute("SELECT sha256, size, near_dup_group FROM items WHERE id=?", (iid,)).fetchone()
    if r is not None and r[0] and (r[1] or 0) > 0:
        rows = con.execute(f"{_ITEM_SEL} WHERE i.sha256 = ? AND i.id <> ? AND i.is_dir = 0 ORDER BY i.id LIMIT ?",
                           (r[0], iid, PER_RELATION + 1)).fetchall()
        for x in _capped(rows, PER_RELATION, g):
            out.append((f"item:{x[0]}", _item_fields(x), (me, f"item:{x[0]}", "same_hash", 1)))
    if is_email:
        tid = con.execute("SELECT thread_id FROM emails WHERE item_id=?", (iid,)).fetchone()[0]
        if tid is not None:
            rows = con.execute(f"{_ITEM_SEL} JOIN emails t ON t.item_id = i.id WHERE t.thread_id = ? AND i.id <> ? "
                               f"ORDER BY t.sent_at IS NULL, t.sent_at, i.id LIMIT ?",
                               (tid, iid, PER_RELATION + 1)).fetchall()
            for x in _capped(rows, PER_RELATION, g):
                out.append((f"item:{x[0]}", _item_fields(x), (me, f"item:{x[0]}", "thread", 1)))
    if r is not None and r[2] is not None:
        rows = con.execute(f"{_ITEM_SEL} WHERE i.near_dup_group = ? AND i.id <> ? AND i.is_dir = 0 ORDER BY i.id "
                           f"LIMIT ?", (r[2], iid, PER_RELATION + 1)).fetchall()
        for x in _capped(rows, PER_RELATION, g):
            out.append((f"item:{x[0]}", _item_fields(x), (me, f"item:{x[0]}", "near_dup", 1)))
    return out


def _prefetch_people(con, idt, item_ids: list[int], g: _Graph):
    """Communications per item for a whole BFS level in a few queries (comms has no item index: one scan for all
    chat sources of the level instead of one per item). E-mails come from the emails table (same data as comms)."""
    todo = sorted({i for i in item_ids if i not in g.people})
    if not todo:
        return
    for i in todo:
        g.people[i] = {}
    chat_items = []
    for part in chunks(todo):
        qm = qmarks(len(part))
        for iid, frm, to, cc, bcc in con.execute(f"SELECT item_id, from_addr, to_addrs, cc_addrs, bcc_addrs FROM "
                                                 f"emails WHERE item_id IN ({qm})", part):
            agg = g.people[iid]
            if frm:
                agg.setdefault(idt.resolve(frm), [0, 0])[0] = 1
            for col in (to, cc, bcc):
                for a in jloads(col, []) or []:
                    if a and a != frm:
                        agg.setdefault(idt.resolve(str(a)), [0, 0])[1] = 1
        chat_items += [r[0] for r in con.execute(f"SELECT DISTINCT item_id FROM artifacts WHERE item_id IN ({qm}) "
                                                 f"AND type = 'chat.message'", part)]
    for part in chunks(sorted(set(chat_items))):
        qm = qmarks(len(part))
        for col, slot in (("sender", 0), ("recipient", 1)):
            for iid, who, n in con.execute(f"SELECT item_id, {col}, COUNT(DISTINCT COALESCE(artifact_id, 0)) "
                                           f"FROM comms WHERE item_id IN ({qm}) GROUP BY item_id, {col}", part):
                if who:
                    g.people[iid].setdefault(idt.resolve(who), [0, 0])[slot] += n


def _item_people(con, idt, iid: int, g: _Graph) -> list[tuple[str, int, int]]:
    """[(canonical id, messages sent, messages received)] for the communications recorded in an item."""
    _prefetch_people(con, idt, [iid], g)
    agg = g.people.get(iid, {})
    people = sorted(((k, v[0], v[1]) for k, v in agg.items() if k), key=lambda x: (-(x[1] + x[2]), x[0]))
    return _capped(people, PER_RELATION, g)


def _expand_entity(con, eid: int, g: _Graph) -> list[tuple]:
    me = f"entity:{eid}"
    rows = con.execute(
        "SELECT i.id, i.name, i.category, em.item_id IS NOT NULL, em.subject, h.count FROM entity_hits h "
        "JOIN items i ON i.id = h.item_id LEFT JOIN emails em ON em.item_id = i.id WHERE h.entity_id = ? "
        "ORDER BY h.count DESC, COALESCE(i.doc_time, i.mtime) IS NULL, COALESCE(i.doc_time, i.mtime), i.id LIMIT ?",
        (eid, ITEMS_PER_HUB + 1)).fetchall()
    return [(f"item:{r[0]}", _item_fields(r[:5]), (f"item:{r[0]}", me, "mentions", r[5]))
            for r in _capped(rows, ITEMS_PER_HUB, g)]


def _expand_person(con, idt, canon: str, g: _Graph) -> list[tuple]:
    me = f"person:{canon}"
    members = sorted(idt.members.get(canon, {canon}))
    qm = qmarks(len(members))
    rows = con.execute(
        f"SELECT c.item_id, COUNT(DISTINCT CASE WHEN c.sender IN ({qm}) THEN COALESCE(c.artifact_id, 0) END), "
        f"COUNT(DISTINCT CASE WHEN c.recipient IN ({qm}) AND c.sender NOT IN ({qm}) THEN COALESCE(c.artifact_id, 0) "
        f"END), MIN(c.ts) FROM comms c WHERE (c.sender IN ({qm}) OR c.recipient IN ({qm})) AND c.item_id IS NOT NULL "
        f"GROUP BY c.item_id ORDER BY COUNT(*) DESC, MIN(c.ts) IS NULL, MIN(c.ts), c.item_id LIMIT ?",
        (*members, *members, *members, *members, *members, ITEMS_PER_HUB + 1)).fetchall()
    rows = _capped(rows, ITEMS_PER_HUB, g)
    info = {}
    ids = [r[0] for r in rows]
    for part in chunks(ids):
        for x in con.execute(f"{_ITEM_SEL} WHERE i.id IN ({qmarks(len(part))})", part):
            info[x[0]] = x
    out = []
    for iid, sent, recv, _ts in rows:
        if iid not in info:
            continue
        nid = f"item:{iid}"
        if sent:
            out.append((nid, _item_fields(info[iid]), (me, nid, "sent", sent)))
        if recv:
            out.append((nid, _item_fields(info[iid]), (nid, me, "received", recv)))
    return out


# ------------------------------------------------------------------ endpoint
@router.get("/cases/{c}/connections")
def connections(c: str, request: Request, item_id: int | None = None, entity_id: int | None = None,
                identity: str | None = None, depth: int = 1, limit: int = 150):
    given = [x for x in (item_id, entity_id, identity) if x is not None and x != ""]
    if len(given) != 1:
        raise HTTPException(400, "Exactly one of item_id, entity_id or identity is required")
    if depth not in (1, 2):
        raise HTTPException(400, f"depth must be 1 or 2 (got {depth})")
    if limit < 1:
        raise HTTPException(400, f"limit must be >= 1 (got {limit})")
    limit = min(limit, MAX_LIMIT)
    g = _Graph(limit)
    with state_of(request).ro(c) as case, snapshot(case.db):
        con = case.db
        idt = identities(con)
        if item_id is not None:
            r = con.execute(f"{_ITEM_SEL} WHERE i.id = ?", (item_id,)).fetchone()
            if r is None:
                raise HTTPException(404, f"Item not found: {item_id}")
            root = f"item:{item_id}"
            g.node(root, _item_fields(r))
        elif entity_id is not None:
            e = con.execute("SELECT id, type, value, display FROM entities WHERE id=?", (entity_id,)).fetchone()
            if e is None:
                raise HTTPException(404, f"Entity not found: {entity_id}")
            root = f"entity:{entity_id}"
            g.node(root, {"kind": "entity", "ref_id": e[0], "label": e[3] or e[2], "type": e[1]})
        else:
            canon = idt.resolve(identity.strip())
            if canon not in idt.members:
                raise HTTPException(404, f"Unknown identity (no communications recorded): {identity}")
            root = f"person:{canon}"
            g.node(root, {"kind": "person", "ref_id": canon, "label": idt.labels.get(canon, canon),
                          "type": _node_type(canon)})
        frontier = [root]
        for _ in range(depth):
            _prefetch_people(con, idt, [int(x[5:]) for x in frontier if x.startswith("item:")], g)
            nxt = []
            for nid in frontier:
                if g.full:
                    g.truncated = True
                    break
                kind, ref = nid.split(":", 1)
                if kind == "item":
                    nb = _expand_item(con, idt, int(ref), g)
                elif kind == "entity":
                    nb = _expand_entity(con, int(ref), g)
                else:
                    nb = _expand_person(con, idt, ref, g)
                for other, fields, (src, dst, ekind, w) in nb:
                    new = other not in g.nodes
                    if g.node(other, fields):
                        g.edge(src, dst, ekind, w)
                        if new:
                            nxt.append(other)
            frontier = nxt
        _counts(con, g)
    return {"nodes": list(g.nodes.values()), "edges": list(g.edges.values()), "truncated": g.truncated}


def _counts(con, g: _Graph):
    """count: entity -> number of items containing it; person -> communication records involving it."""
    eids = [n["ref_id"] for n in g.nodes.values() if n["kind"] == "entity"]
    for part in chunks(eids):
        for eid, n in con.execute(f"SELECT entity_id, COUNT(*) FROM entity_hits WHERE entity_id IN "
                                  f"({qmarks(len(part))}) GROUP BY entity_id", part):
            g.nodes[f"entity:{eid}"]["count"] = n
    for n in g.nodes.values():
        if n["kind"] == "entity":
            n.setdefault("count", 0)
    people = [n for n in g.nodes.values() if n["kind"] == "person"]
    if people:
        idt = identities(con)
        raw = {r[0]: r[1] for r in con.execute(
            "SELECT x, COUNT(*) FROM (SELECT sender x FROM comms UNION ALL SELECT recipient FROM comms) GROUP BY x")}
        for n in people:
            n["count"] = sum(raw.get(m, 0) for m in idt.members.get(n["ref_id"], {n["ref_id"]}))
