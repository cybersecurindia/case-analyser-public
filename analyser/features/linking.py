"""Linked data for findings (docs/FEATURES_B1.md §2) — shared, side-effect free link computation.

    compute_auto_links(con, finding_row) -> list[dict]

`finding_row` is a `findings` row (sqlite3.Row or dict) with at least target_kind, item_id, artifact_id,
entity_id and excerpt (dict or its JSON text). The result is the list of auto links in their final, deterministic
order; each link is `{kind, item_id, artifact_id, entity_id, label}` (exactly one of the ids set, except label-only
participant links whose identifier has no extracted entity). Nothing is written.

Kinds, in output order, with caps (all orderings have an id tie-breaker, so equal data gives equal output):

* family         — for an artifact: its source item first; then the non-folder ancestors (nearest first:
                   parent e-mail / container chain, max 50) and the other members of the same family
                   (attachments, siblings; by id, max 100).
* thread         — other e-mails with the same emails.thread_id, by sent_at (max 100).
* conversation   — chat targets (chat.message artifact, chat excerpt): the 10 messages before and the 10 after
                   in the same chat (same source item and data.chat), chronological.
* participant    — sender / recipients (e-mail From/To/Cc/Bcc, chat comms) linked to their email/phone/person
                   entities; identifiers of the same person found by identity resolution (analyser/api/identity.py)
                   are linked with the raw identifier and the merge rule in the label. An identifier with no
                   extracted entity is kept as a label-only link. Entity targets of type email/phone/person get
                   the other identifiers of the same person. Max 50.
* identifier     — entities found in the target (item: its entity hits; excerpt / artifact: entities re-extracted
                   from the excerpt / record text with the ingest extractor), types iban, card, btc, eth, phone,
                   email, url, ip; ordered by type, then spread; label "IBAN DE28 … — also in 42 items
                   (3 custodians)". Max 50.
* connected      — items sharing >= 1 strong identifier (iban, card, btc, eth, phone, email) with the target, ranked
                   by number of shared identifiers (desc), then document date (chronological), then id (max 50).
                   For an entity target: the items containing that entity (any type).
* duplicate      — same SHA-256 (non-empty files), and for e-mails the same normalised message hash (max 50).
* near_duplicate — same near_dup_group (max 50).

Each item appears at most once per finding, under the most specific relationship in the priority
family > duplicate > thread > near_duplicate > connected; each entity at most once (participant > identifier).
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading

from analyser.api import identity as idmod
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core.cas import CAS
from analyser.extract.entities import extract_entities

KIND_ORDER = ("family", "thread", "conversation", "participant", "identifier", "connected", "duplicate",
              "near_duplicate", "related")
KIND_RANK = {k: i for i, k in enumerate(KIND_ORDER)}
CAPS = {"ancestors": 50, "family": 100, "thread": 100, "conversation": 10, "participant": 50, "identifier": 50,
        "connected": 50, "duplicate": 50, "near_duplicate": 50}
IDENTIFIER_TYPES = ("iban", "card", "btc", "eth", "phone", "email", "url", "ip")
STRONG_TYPES = ("iban", "card", "btc", "eth", "phone", "email")
TYPE_RANK = {t: i for i, t in enumerate(IDENTIFIER_TYPES)}
TYPE_LABEL = {"iban": "IBAN", "card": "Card", "btc": "Bitcoin address", "eth": "Ethereum address", "phone": "Phone",
              "email": "E-mail", "url": "URL", "ip": "IP", "domain": "Domain", "person": "Person"}
MAX_TARGET_ENTITIES = 200     # strong identifiers of one target considered for "connected"
LABEL_TEXT_MAX = 200


def type_label(t: str | None) -> str:
    return TYPE_LABEL.get(t or "", (t or "entity").upper())


def _clip(s, n: int = LABEL_TEXT_MAX) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def link_key(link) -> tuple:
    """Identity of a link for refresh: kind + target ids (+ label for label-only links)."""
    ids = (link["item_id"], link["artifact_id"], link["entity_id"])
    return (link["kind"], *ids, link["label"] if ids == (None, None, None) else None)


# ------------------------------------------------------------------ identity resolution (cached)
_id_lock = threading.Lock()
_id_cache: dict[str, tuple[tuple, idmod.Identities]] = {}


def identities(con: sqlite3.Connection) -> idmod.Identities:
    """identity.build() cached on the communication data itself (comms / emails / artifacts / items only ever grow
    through ingest), so writes to findings or the audit log do not force a rebuild."""
    db_file = con.execute("PRAGMA database_list").fetchone()[2] or ""
    ver = tuple(con.execute("SELECT (SELECT MAX(id) FROM comms), (SELECT MAX(item_id) FROM emails), "
                            "(SELECT MAX(id) FROM artifacts), (SELECT MAX(id) FROM items)").fetchone())
    with _id_lock:
        hit = _id_cache.get(db_file)
        if hit and hit[0] == ver:
            return hit[1]
    idt = idmod.build(con)
    if db_file:
        with _id_lock:
            _id_cache[db_file] = (ver, idt)
    return idt


# ------------------------------------------------------------------ accumulator
class _Acc:
    def __init__(self, anchor_item: int | None):
        self.out: list[dict] = []
        self.items: set[int] = {anchor_item} if anchor_item is not None else set()
        self.entities: set[int] = set()
        self.artifacts: set[int] = set()
        self.labels: set[tuple] = set()
        self.count: dict[str, int] = {}

    def full(self, kind: str) -> bool:
        return self.count.get(kind, 0) >= CAPS.get(kind, 10 ** 9)

    def _add(self, kind, label, item_id=None, artifact_id=None, entity_id=None):
        self.out.append({"kind": kind, "item_id": item_id, "artifact_id": artifact_id, "entity_id": entity_id,
                         "label": label})
        self.count[kind] = self.count.get(kind, 0) + 1
        return True

    def item(self, kind, iid, label) -> bool:
        if iid is None or iid in self.items or self.full(kind):
            return False
        self.items.add(iid)
        return self._add(kind, label, item_id=iid)

    def entity(self, kind, eid, label) -> bool:
        if eid is None or eid in self.entities or self.full(kind):
            return False
        self.entities.add(eid)
        return self._add(kind, label, entity_id=eid)

    def artifact(self, kind, aid, label) -> bool:
        if aid is None or aid in self.artifacts or self.full(kind):
            return False
        self.artifacts.add(aid)
        return self._add(kind, label, artifact_id=aid)

    def label_only(self, kind, label) -> bool:
        if (kind, label) in self.labels or self.full(kind):
            return False
        self.labels.add((kind, label))
        return self._add(kind, label)


# ------------------------------------------------------------------ helpers
def _custodians(con) -> dict[int, str]:
    return {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}


def _flatten(v, out: list):
    """String values of a parsed record (numbers such as epoch timestamps are not text and are skipped)."""
    if isinstance(v, dict):
        for x in v.values():
            _flatten(x, out)
    elif isinstance(v, (list, tuple)):
        for x in v:
            _flatten(x, out)
    elif isinstance(v, str):
        out.append(v)


def _entities_in_text(con, text: str) -> list[tuple]:
    """Entities (id, type, value, display) of the case found in `text` by the ingest extractor (same normalisation)."""
    if not text:
        return []
    found = extract_entities(text, limit=500, want=set(IDENTIFIER_TYPES))
    out = []
    for e in found:
        r = con.execute("SELECT id, type, value, display FROM entities WHERE type=? AND value=?",
                        (e["type"], e["value"])).fetchone()
        if r is not None:
            out.append(tuple(r))
    return out


class _EntityIndex:
    """Maps a communication identifier (address / phone / name) to entities of type email / phone / person."""

    def __init__(self, con):
        self.con = con
        self._phones: dict[str, list] | None = None
        self._persons: dict[str, list] | None = None

    def lookup(self, ident: str) -> list[tuple]:
        k = idmod.key_of(ident)
        if not k:
            return []
        if k.startswith("e:"):
            r = self.con.execute("SELECT id, type, value, display FROM entities WHERE type='email' AND value=?",
                                 (k[2:],)).fetchone()
            return [tuple(r)] if r else []
        if k.startswith("p:"):
            if self._phones is None:
                self._phones = {}
                for r in self.con.execute("SELECT id, type, value, display FROM entities WHERE type='phone' "
                                          "ORDER BY id"):
                    digits = re.sub(r"\D", "", r[2] or "")
                    if len(digits) >= 6:
                        self._phones.setdefault(digits[-9:], []).append(tuple(r))
            return list(self._phones.get(k[2:], []))
        r = self.con.execute("SELECT id, type, value, display FROM entities WHERE type='person' AND value=?",
                             (" ".join(str(ident).split()),)).fetchone()
        if r is not None:
            return [tuple(r)]
        if self._persons is None:
            self._persons = {}
            for r in self.con.execute("SELECT id, type, value, display FROM entities WHERE type='person' ORDER BY id"):
                self._persons.setdefault(idmod.norm_name(r[2]), []).append(tuple(r))
        return list(self._persons.get(k[2:], []))


class _MergeRules:
    """Explains (truthfully, from case records) why two identifiers were merged into one person."""

    def __init__(self, con):
        self.con = con
        self._contacts: list[tuple] | None = None

    def contacts(self) -> list[tuple]:
        if self._contacts is None:
            self._contacts = []
            for aid, data in self.con.execute("SELECT id, data FROM artifacts WHERE type='contact' ORDER BY id"):
                d = jloads(data, {}) or {}
                if not isinstance(d, dict):
                    continue
                vals = [d.get("name")] + list(d.get("phones") or []) + list(d.get("emails") or [])
                keys = {idmod.key_of(str(v)) for v in vals if v}
                keys.discard(None)
                self._contacts.append((aid, d.get("name") or "", keys))
        return self._contacts

    def rule(self, a: str, b: str) -> str:
        ka, kb = idmod.key_of(a), idmod.key_of(b)
        if ka and ka == kb:
            return "same normalised identifier"
        for aid, name, keys in self.contacts():
            if ka in keys and kb in keys:
                return f"both on contact card “{name}” (artifact {aid})" if name else \
                    f"both on one contact card (artifact {aid})"
        pair = {ka[:1] if ka else "", kb[:1] if kb else ""}
        if pair == {"e", "n"}:
            addr, nm = (ka[2:], kb[2:]) if ka.startswith("e:") else (kb[2:], ka[2:])
            for (fn,) in self.con.execute("SELECT DISTINCT from_name FROM emails WHERE from_addr=? AND "
                                          "from_name IS NOT NULL", (addr,)):
                if idmod.norm_name(fn) == nm:
                    return "e-mail sender display name"
            local = idmod.norm_name(re.sub(r"[._-]+", " ", addr.split("@")[0]))
            if local == nm:
                return "e-mail address local part matches the name"
        return "merged through other shared identifiers of the same person"


def _item_row(con, iid):
    return con.execute("SELECT id, parent_id, family_id, custodian_id, vpath, name, is_dir, is_container, size, "
                       "category, sha256, near_dup_group FROM items WHERE id=?", (iid,)).fetchone()


def _email_row(con, iid):
    return con.execute("SELECT item_id, thread_id, subject, from_addr, from_name, to_addrs, cc_addrs, bcc_addrs, "
                       "sent_at, msg_hash FROM emails WHERE item_id=?", (iid,)).fetchone()


# ------------------------------------------------------------------ kinds
def _family(con, acc: _Acc, anchor, is_email: bool, source_of_artifact: bool):
    if source_of_artifact:
        # the anchor is the source item of the bookmarked record: link it explicitly
        acc.items.discard(anchor["id"])
        acc.item("family", anchor["id"], f"Source item of this record: {_clip(anchor['name'])}"
                                         f" ({anchor['category'] or 'Unknown'})")
    anc = con.execute(
        "WITH RECURSIVE anc(id, lvl) AS (SELECT parent_id, 1 FROM items WHERE id = ? AND parent_id IS NOT NULL "
        " UNION ALL SELECT i.parent_id, anc.lvl + 1 FROM items i JOIN anc ON i.id = anc.id "
        " WHERE i.parent_id IS NOT NULL AND anc.lvl < 500) "
        "SELECT i.id, i.name, i.is_dir, i.is_container, i.category, e.item_id IS NOT NULL, e.subject, e.from_addr, "
        "e.sent_at FROM anc CROSS JOIN items i ON i.id = anc.id LEFT JOIN emails e ON e.item_id = i.id "
        "WHERE i.is_dir = 0 ORDER BY anc.lvl LIMIT ?", (anchor["id"], CAPS["ancestors"])).fetchall()
    first = True
    for aid, name, _isdir, is_cont, cat, is_em, subj, frm, sent in anc:
        rel = "Parent" if first else "Enclosing"
        first = False
        if is_em:
            label = f"{rel} e-mail: {_clip(subj or name)} — {frm or 'unknown sender'}, {iso(sent) or 'no date'}"
        elif is_cont:
            label = f"{rel} container: {_clip(name)} ({cat or 'Unknown'})"
        else:
            label = f"{rel} item: {_clip(name)} ({cat or 'Unknown'})"
        # ancestors do not count against the family-member cap
        if aid not in acc.items:
            acc.items.add(aid)
            acc._add("family", label, item_id=aid)
    if anchor["family_id"] is None:
        return
    rows = con.execute("SELECT id, name, parent_id, category FROM items WHERE family_id = ? AND id <> ? AND is_dir = 0 "
                       "ORDER BY id LIMIT ?", (anchor["family_id"], anchor["id"],
                                               CAPS["family"] + len(acc.items) + 1)).fetchall()
    parents = {}
    pids = sorted({r[2] for r in rows if r[2] is not None})
    for part in chunks(pids):
        for pid, pname, pem in con.execute(
                f"SELECT i.id, i.name, e.item_id IS NOT NULL FROM items i LEFT JOIN emails e ON e.item_id = i.id "
                f"WHERE i.id IN ({qmarks(len(part))})", part):
            parents[pid] = (pname, bool(pem))
    added = 0
    for iid, name, pid, cat in rows:
        if added >= CAPS["family"]:
            break
        if iid in acc.items:
            continue
        pname, pem = parents.get(pid, ("", False))
        if pid == anchor["id"]:
            label = f"{'Attachment' if is_email else 'Embedded item'}: {_clip(name)} ({cat or 'Unknown'})"
        elif pid is not None and pid == anchor["parent_id"]:
            label = f"{'Sibling attachment' if pem else 'Sibling item'}: {_clip(name)} ({cat or 'Unknown'})"
        else:
            label = f"Family member: {_clip(name)} ({cat or 'Unknown'}) inside {_clip(pname, 80)}"
        acc.items.add(iid)
        acc._add("family", label, item_id=iid)
        added += 1


def _duplicates(con, acc: _Acc, anchor, em, cust):
    if anchor["is_dir"]:
        return
    if anchor["sha256"] and (anchor["size"] or 0) > 0:
        for iid, vpath, cid in con.execute(
                "SELECT id, vpath, custodian_id FROM items WHERE sha256 = ? AND id <> ? AND is_dir = 0 ORDER BY id "
                "LIMIT ?", (anchor["sha256"], anchor["id"], CAPS["duplicate"] + len(acc.items))):
            acc.item("duplicate", iid, f"Exact duplicate (same SHA-256) — {cust.get(cid) or 'no custodian'}: "
                                       f"{_clip(vpath, 300)}")
    if em is not None and em["msg_hash"]:
        for iid, vpath, cid in con.execute(
                "SELECT i.id, i.vpath, i.custodian_id FROM emails e JOIN items i ON i.id = e.item_id "
                "WHERE e.msg_hash = ? AND e.item_id <> ? ORDER BY i.id LIMIT ?",
                (em["msg_hash"], anchor["id"], CAPS["duplicate"] + len(acc.items))):
            acc.item("duplicate", iid, f"Same e-mail message (normalised header/body hash) — "
                                       f"{cust.get(cid) or 'no custodian'}: {_clip(vpath, 300)}")


def _thread(con, acc: _Acc, anchor, em):
    if em is None or em["thread_id"] is None:
        return
    for iid, subj, frm, sent, name in con.execute(
            "SELECT e.item_id, e.subject, e.from_addr, e.sent_at, i.name FROM emails e "
            "JOIN items i ON i.id = e.item_id WHERE e.thread_id = ? AND e.item_id <> ? "
            "ORDER BY e.sent_at IS NULL, e.sent_at, e.item_id LIMIT ?",
            (em["thread_id"], anchor["id"], CAPS["thread"] + len(acc.items))):
        acc.item("thread", iid, f"Thread message: {_clip(subj or name)} — {frm or 'unknown sender'}, "
                                f"{iso(sent) or 'no date'}")


def _near_dups(con, acc: _Acc, anchor, cust):
    if anchor["near_dup_group"] is None:
        return
    for iid, name, cid in con.execute(
            "SELECT id, name, custodian_id FROM items WHERE near_dup_group = ? AND id <> ? AND is_dir = 0 ORDER BY id "
            "LIMIT ?", (anchor["near_dup_group"], anchor["id"], CAPS["near_duplicate"] + len(acc.items))):
        acc.item("near_duplicate", iid, f"Near-duplicate (similar text, group {anchor['near_dup_group']}) — "
                                        f"{cust.get(cid) or 'no custodian'}: {_clip(name)}")


def chat_line(ts, sender, text) -> str:
    return f"[{iso(ts) or 'no timestamp'}] {sender or 'unknown sender'}: {text or ''}"


def _chat_msg(data) -> tuple[str | None, str]:
    d = jloads(data, {}) or {}
    if not isinstance(d, dict):
        d = {}
    text = d.get("text")
    if text is None:
        text = d.get("body") or ""
    return d.get("sender"), str(text)


def _conversation(con, acc: _Acc, item_id: int, chat, first: tuple, last: tuple):
    """first/last = (ts, id) of the first/last message of the target."""
    key = "(ts IS NULL, COALESCE(ts, 0), id)"
    base = "SELECT id, ts, data FROM artifacts WHERE item_id = ? AND type = 'chat.message' AND " \
           "json_extract(data, '$.chat') IS ? AND "
    n = CAPS["conversation"]
    before = con.execute(base + f"{key} < (?, ?, ?) ORDER BY ts IS NULL DESC, COALESCE(ts, 0) DESC, id DESC LIMIT ?",
                         (item_id, chat, int(first[0] is None), first[0] or 0, first[1], n)).fetchall()
    after = con.execute(base + f"{key} > (?, ?, ?) ORDER BY ts IS NULL, COALESCE(ts, 0), id LIMIT ?",
                        (item_id, chat, int(last[0] is None), last[0] or 0, last[1], n)).fetchall()
    for aid, ts, data in list(reversed(before)) + list(after):
        sender, text = _chat_msg(data)
        acc.artifacts.add(aid)
        acc._add("conversation", _clip(chat_line(ts, sender, text)), artifact_id=aid)


def _participants(con, acc: _Acc, raws: list[tuple[str, str, str | None]]):
    """raws: (role, raw identifier, display name or None), in display order."""
    if not raws:
        return
    ents = _EntityIndex(con)
    for role, raw, name in raws:
        if acc.full("participant"):
            return
        label = f"{role}: {name} <{raw}>" if name and name != raw else f"{role}: {raw}"
        matches = ents.lookup(raw)
        if matches:
            for eid, et, ev, ed in matches:
                lab = label if len(matches) == 1 else f"{label} — {type_label(et)} {ed or ev}"
                acc.entity("participant", eid, _clip(lab, 300))
        else:
            acc.label_only("participant", _clip(f"{label} (no extracted entity)", 300))
        if name and "@" in raw:
            for eid, _et, _ev, _ed in ents.lookup(name):
                acc.entity("participant", eid, _clip(f"{role} (display name): {name}", 300))
    idt = identities(con)
    rules = _MergeRules(con)
    for _role, raw, name in raws:
        cid = idt.resolve(raw)
        if cid not in idt.members:
            continue
        others = sorted((set(idt.members[cid]) | set(idt.aliases.get(cid, [])) | {cid}) - {raw, name},
                        key=lambda x: (x.lower(), x))
        for x in others:
            for eid, et, ev, ed in ents.lookup(x):
                if eid in acc.entities:
                    continue
                if acc.full("participant"):
                    return
                acc.entity("participant", eid, _clip(
                    f"{type_label(et)} {ed or ev}: same person as {raw} (identity resolution: {rules.rule(raw, x)};"
                    f" resolved identifier “{x}”)", 400))


def _identifier_labels(con, ents: list[tuple], anchor_item: int | None) -> dict[int, tuple[str, int]]:
    """{entity_id: (label, number of other items)} with the spread across other items / custodians."""
    ids = [e[0] for e in ents]
    stats: dict[int, tuple[int, int]] = {}
    for part in chunks(ids):
        for eid, n, k in con.execute(
                f"SELECT h.entity_id, COUNT(*), COUNT(DISTINCT i.custodian_id) FROM entity_hits h "
                f"JOIN items i ON i.id = h.item_id WHERE h.entity_id IN ({qmarks(len(part))}) AND h.item_id IS NOT ? "
                f"GROUP BY h.entity_id", (*part, anchor_item)):
            stats[eid] = (n, k)
    out = {}
    for eid, et, ev, ed in ents:
        n, k = stats.get(eid, (0, 0))
        if n == 0:
            spread = "not found in any other item"
        else:
            spread = f"also in {_plural(n, 'item')}" + (f" ({_plural(k, 'custodian')})" if k else "")
        out[eid] = (f"{type_label(et)} {ed or ev} — {spread}", n)
    return out


def _identifiers(con, acc: _Acc, ents: list[tuple], anchor_item: int | None):
    ents = [e for e in ents if e[1] in TYPE_RANK]
    if not ents:
        return
    labels = _identifier_labels(con, ents, anchor_item)
    ents.sort(key=lambda e: (TYPE_RANK[e[1]], -labels[e[0]][1], (e[3] or e[2]).lower(), e[0]))
    for eid, _et, _ev, _ed in ents:
        if acc.full("identifier"):
            break
        acc.entity("identifier", eid, _clip(labels[eid][0], 300))


def _connected(con, acc: _Acc, ents: list[tuple], anchor_item: int | None, entity_target: bool = False):
    if entity_target:
        strong = ents
    else:
        strong = sorted((e for e in ents if e[1] in STRONG_TYPES), key=lambda e: (TYPE_RANK[e[1]], e[0]))
    strong = strong[:MAX_TARGET_ENTITIES]
    if not strong:
        return
    by_id = {e[0]: e for e in strong}
    ids = list(by_id)
    rows = con.execute(
        f"SELECT h.item_id, COUNT(*) AS shared, group_concat(h.entity_id), SUM(h.count) FROM entity_hits h "
        f"JOIN items i ON i.id = h.item_id WHERE h.entity_id IN ({qmarks(len(ids))}) AND h.item_id IS NOT ? "
        f"AND i.is_dir = 0 GROUP BY h.item_id "
        f"ORDER BY shared DESC, COALESCE(i.doc_time, i.mtime) IS NULL, COALESCE(i.doc_time, i.mtime), h.item_id "
        f"LIMIT ?", (*ids, anchor_item, CAPS["connected"] + len(acc.items))).fetchall()
    for iid, _shared, eids, occurrences in rows:
        if acc.full("connected"):
            break
        if iid in acc.items:
            continue
        if entity_target:
            e = strong[0]
            label = f"Contains {type_label(e[1])} {e[3] or e[2]} ({_plural(int(occurrences or 1), 'occurrence')})"
        else:
            shared_e = sorted((by_id[int(x)] for x in str(eids).split(",") if int(x) in by_id),
                              key=lambda e: (TYPE_RANK.get(e[1], 99), (e[3] or e[2]).lower()))
            names = "; ".join(f"{type_label(e[1])} {e[3] or e[2]}" for e in shared_e[:3])
            more = f" (+{len(shared_e) - 3} more)" if len(shared_e) > 3 else ""
            label = f"Shares {_plural(len(shared_e), 'identifier')}: {names}{more}"
        acc.item("connected", iid, _clip(label, 400))


# ------------------------------------------------------------------ public
def compute_auto_links(con: sqlite3.Connection, finding_row) -> list[dict]:
    """Compute the auto links of a finding (see module docstring). Read-only; deterministic."""
    saved = con.row_factory
    con.row_factory = sqlite3.Row
    try:
        return _compute(con, dict(finding_row))
    finally:
        con.row_factory = saved


def _compute(con: sqlite3.Connection, f: dict) -> list[dict]:
    kind = f.get("target_kind")
    excerpt = f.get("excerpt")
    if isinstance(excerpt, str):
        excerpt = jloads(excerpt, None)
    cust = _custodians(con)

    if kind == "entity":
        e = con.execute("SELECT id, type, value, display FROM entities WHERE id=?", (f.get("entity_id"),)).fetchone()
        if e is None:
            return []
        acc = _Acc(None)
        acc.entities.add(e[0])
        if e[1] in ("email", "phone", "person"):
            _entity_participants(con, acc, tuple(e))
        _connected(con, acc, [tuple(e)], None, entity_target=True)
        return _ordered(acc.out)

    art = None
    if kind == "artifact":
        art = con.execute("SELECT id, item_id, type, ts, title, data, locator FROM artifacts WHERE id=?",
                          (f.get("artifact_id"),)).fetchone()
        if art is None:
            return []
        item_id = art["item_id"]
    elif kind in ("item", "excerpt"):
        item_id = f.get("item_id")
    else:
        return []
    anchor = _item_row(con, item_id)
    if anchor is None:
        return []
    em = _email_row(con, anchor["id"])
    acc = _Acc(anchor["id"])
    item_level = kind in ("item", "excerpt")

    # items, in priority order
    _family(con, acc, anchor, em is not None, source_of_artifact=kind == "artifact")
    if item_level:
        _duplicates(con, acc, anchor, em, cust)
        _thread(con, acc, anchor, em)
        _near_dups(con, acc, anchor, cust)

    # conversation + participants
    raws: list[tuple[str, str, str | None]] = []
    chat_ids: list[int] = []
    if kind == "artifact" and art["type"] == "chat.message":
        chat_ids = [art["id"]]
    elif kind == "excerpt" and isinstance(excerpt, dict) and excerpt.get("type") == "chat":
        chat_ids = [int(x) for x in excerpt.get("artifact_ids") or []]
    if chat_ids:
        rows = []
        for part in chunks(chat_ids):
            rows += con.execute(f"SELECT id, ts, json_extract(data, '$.chat') FROM artifacts WHERE id IN "
                                f"({qmarks(len(part))})", part).fetchall()
        rows.sort(key=lambda r: (r[1] is None, r[1] or 0, r[0]))
        if rows:
            acc.artifacts.update(r[0] for r in rows)
            _conversation(con, acc, anchor["id"], rows[0][2], (rows[0][1], rows[0][0]), (rows[-1][1], rows[-1][0]))
            raws = _chat_raws(con, [r[0] for r in rows])
    elif em is not None and item_level:
        raws = _email_raws(em)
    elif kind == "item":
        raws = _item_comm_raws(con, anchor["id"])
    _participants(con, acc, raws)

    # identifiers + connected
    if kind == "item":
        ents = [tuple(r) for r in con.execute(
            f"SELECT e.id, e.type, e.value, e.display FROM entity_hits h JOIN entities e ON e.id = h.entity_id "
            f"WHERE h.item_id = ? AND e.type IN ({qmarks(len(IDENTIFIER_TYPES))}) ORDER BY e.id",
            (anchor["id"], *IDENTIFIER_TYPES))]
    elif kind == "excerpt":
        ents = _entities_in_text(con, _excerpt_text(con, anchor, excerpt))
    else:
        parts = [art["title"] or ""]
        _flatten(jloads(art["data"], {}), parts)
        ents = _entities_in_text(con, "\n".join(parts))
    _identifiers(con, acc, ents, anchor["id"])
    _connected(con, acc, ents, anchor["id"])
    return _ordered(acc.out)


def _ordered(links: list[dict]) -> list[dict]:
    return sorted(links, key=lambda x: KIND_RANK.get(x["kind"], 99))   # stable: keeps the computed rank per kind


def _excerpt_text(con, anchor, ex) -> str:
    """Text of an excerpt for identifier extraction. Hex excerpts: the byte range re-read from the case store and
    decoded as Latin-1 (ASCII identifiers); falls back to the stored preview if the store is unavailable."""
    if not isinstance(ex, dict):
        return ""
    if ex.get("type") in ("text", "chat"):
        return ex.get("text") or ""
    if ex.get("type") == "hex":
        try:
            off, n = int(ex["offset"]), int(ex["length"])
            db_file = con.execute("PRAGMA database_list").fetchone()[2] or ""
            store = os.path.join(os.path.dirname(db_file), "store")
            if anchor["sha256"] and os.path.isdir(store):
                cas = CAS(store, con)
                if cas.has(anchor["sha256"]):
                    return cas.read(anchor["sha256"], off, off + n).decode("latin-1")
        except (KeyError, TypeError, ValueError, OSError):
            pass
        try:
            return bytes.fromhex(ex.get("preview_hex") or "").decode("latin-1")
        except ValueError:
            return ""
    return ""


def _email_raws(em) -> list[tuple[str, str, str | None]]:
    out = []
    if em["from_addr"]:
        out.append(("From", em["from_addr"], em["from_name"] if em["from_name"] and "@" not in em["from_name"]
                    else None))
    for role, col in (("To", "to_addrs"), ("Cc", "cc_addrs"), ("Bcc", "bcc_addrs")):
        for a in jloads(em[col], []) or []:
            if a:
                out.append((role, str(a), None))
    seen, uniq = set(), []
    for r in out:
        if (r[0], r[1]) not in seen:
            seen.add((r[0], r[1]))
            uniq.append(r)
    return uniq


def _chat_raws(con, artifact_ids: list[int]) -> list[tuple[str, str, str | None]]:
    senders, recips = [], []
    for part in chunks(artifact_ids):
        for s, r in con.execute(f"SELECT sender, recipient FROM comms WHERE artifact_id IN ({qmarks(len(part))}) "
                                f"ORDER BY ts, id", part):
            if s and s not in senders:
                senders.append(s)
            if r and r not in recips:
                recips.append(r)
    if not senders:   # message without comms rows (e.g. system message): fall back to the parsed sender
        for part in chunks(artifact_ids):
            for (s,) in con.execute(f"SELECT json_extract(data, '$.sender') FROM artifacts WHERE id IN "
                                    f"({qmarks(len(part))}) ORDER BY ts, id", part):
                if s and s not in senders:
                    senders.append(str(s))
    return [("Sender", s, None) for s in senders] + [("Recipient", r, None) for r in recips if r not in senders]


def _item_comm_raws(con, item_id: int) -> list[tuple[str, str, str | None]]:
    """Participants of a whole communication source (chat database / export), most active first, with the number
    of distinct messages each sent and received in it."""
    if con.execute("SELECT 1 FROM artifacts WHERE item_id = ? LIMIT 1", (item_id,)).fetchone() is None:
        return []      # comms rows of non-e-mail items always come from parsed records (artifacts)
    rows = con.execute(
        "SELECT p, SUM(s), SUM(r) FROM ("
        " SELECT sender p, COUNT(DISTINCT COALESCE(artifact_id, 0)) s, 0 r FROM comms WHERE item_id = ? GROUP BY sender"
        " UNION ALL SELECT recipient, 0, COUNT(DISTINCT COALESCE(artifact_id, 0)) FROM comms WHERE item_id = ? "
        " GROUP BY recipient) GROUP BY p ORDER BY SUM(s) + SUM(r) DESC, p LIMIT ?",
        (item_id, item_id, CAPS["participant"])).fetchall()
    return [(f"Participant (sent {_plural(s, 'message')}, received {r})", p, None) for p, s, r in rows if p]


def _entity_participants(con, acc: _Acc, e: tuple):
    _eid, _et, ev, ed = e
    idt = identities(con)
    raw = ed or ev
    cid = idt.resolve(ev)
    if cid not in idt.members:
        cid = idt.resolve(raw)
    if cid not in idt.members:
        return
    ents = _EntityIndex(con)
    rules = _MergeRules(con)
    others = sorted(set(idt.members[cid]) | set(idt.aliases.get(cid, [])) | {cid}, key=lambda x: (x.lower(), x))
    for x in others:
        if idmod.key_of(x) == idmod.key_of(raw):
            continue
        for oid, ot, ov, od in ents.lookup(x):
            if oid in acc.entities:
                continue
            if acc.full("participant"):
                return
            acc.entity("participant", oid, _clip(
                f"{type_label(ot)} {od or ov}: same person as {raw} (identity resolution: {rules.rule(raw, x)};"
                f" resolved identifier “{x}”)", 400))


def describe(links: list[dict]) -> dict:
    """{kind: count} summary (for audit records)."""
    out: dict[str, int] = {}
    for link in links:
        out[link["kind"]] = out.get(link["kind"], 0) + 1
    return {k: out[k] for k in sorted(out, key=lambda k: KIND_RANK.get(k, 99))}


__all__ = ["CAPS", "KIND_ORDER", "chat_line", "compute_auto_links", "describe", "identities", "link_key"]
