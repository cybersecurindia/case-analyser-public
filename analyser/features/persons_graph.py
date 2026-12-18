"""Entity resolution engine for person profiles (analyser/features/persons.py; docs/validation/persons.md).

Nothing here writes to the case. It reads the parsed records of the case and builds an IDENTIFIER GRAPH:

  nodes  normalised identifiers  (kind, value):  phone '+919876543210', email 'ravimehta@gmail.com', whatsapp
         '919876543210', telegram / signal / instagram / facebook / twitter / snapchat usernames or ids, upi
         'ravi@okhdfc', bank_account, imei (first 14 digits), device '<evidence id>'
  edges  "these two identifiers were recorded together", each with the records that say so and a confidence:

    basis            meaning                                                         confidence (one record)
    wa_jid           a WhatsApp JID literally contains the phone number              0.95 (deterministic)
    device_record    IMEI / SIM number in the device's own record (device.info, UFDR) 0.90
    owner_card       the device owner's own contact card ("my card")                 0.80
    account          an account record on a device (identifier -> that device)       0.80
    contact_card     identifiers listed together in ONE contact card                  0.75
    upi_mobile       a UPI ID whose local part is a 10-digit mobile number           0.60
  Several independent records (different source items) asserting the same link combine as 1 - prod(1 - c),
  capped at 0.99. The numbers are fixed, documented heuristics (investigative aid), not probabilities.

Names never create edges: they are ALIASES of identifiers (contact-card names, e-mail display names, UPI
counterparty names). Name similarity (case-folded, Indian-name phonetic key, Devanagari transliteration) only
produces separate weak "possible match" suggestions that are labelled as such and are never applied automatically.

Guards: an identifier that appears in contact cards under many unrelated names (>= SHARED_NAMES distinct name keys,
e.g. an office landline) is marked SHARED and contact-card links through it are not used to group identifiers
(they are still shown as evidence). Links the examiner rejected are removed from the graph.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import unicodedata
from collections import Counter, defaultdict

VERSION = 1
CONF = {"wa_jid": 0.95, "device_record": 0.90, "owner_card": 0.80, "account": 0.80, "contact_card": 0.75,
        "upi_mobile": 0.60}
BASIS_LABEL = {
    "wa_jid": "WhatsApp JID contains the phone number",
    "device_record": "recorded in the device's own record",
    "owner_card": "device owner's own contact card",
    "account": "account record on the device",
    "contact_card": "listed together in a contact card",
    "upi_mobile": "UPI ID built on the mobile number",
}
NAME_MATCH_CONF = 0.3
SHARED_NAMES = 4                # distinct name keys before a contact-card identifier is treated as shared
MAX_CARD_IDENTS = 12            # larger "contact" records (group lists, business cards) do not link identifiers
DEFAULT_MIN_CONF = 0.6
KINDS = ("phone", "email", "whatsapp", "telegram", "signal", "instagram", "facebook", "twitter", "snapchat", "social",
         "upi", "bank_account", "imei", "device", "custodian", "name")
KIND_LABEL = {"phone": "Phone", "email": "E-mail", "whatsapp": "WhatsApp", "telegram": "Telegram", "signal": "Signal",
              "instagram": "Instagram", "facebook": "Facebook", "twitter": "X / Twitter", "snapchat": "Snapchat",
              "social": "Social account", "upi": "UPI ID", "bank_account": "Bank account", "imei": "IMEI",
              "device": "Device (evidence)", "custodian": "Custodian", "name": "Name (examiner-added)"}
# kinds that are strong identifiers (can be looked up in entities / cross-case / watch lists)
ENTITY_KIND = {"phone": "phone", "email": "email", "upi": "upi", "bank_account": "bank_account", "imei": "imei"}

_EMAIL = re.compile(r"^[a-z0-9][a-z0-9._%+'-]{0,63}@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}$")
_UPI = re.compile(r"^[a-z0-9][a-z0-9._-]{1,255}@[a-z][a-z0-9]{1,63}$")
_WA = re.compile(r"^(\d{6,15})(?::\d+)?@(s\.whatsapp\.net|c\.us)$")
_PLATFORM = (("whatsapp", "whatsapp"), ("telegram", "telegram"), ("signal", "signal"), ("instagram", "instagram"),
             ("facebook", "facebook"), ("messenger", "facebook"), ("twitter", "twitter"), ("x.com", "twitter"),
             ("snapchat", "snapchat"))


# ============================================================================ normalisation
def norm_phone(raw) -> str | None:
    """Phone number -> E.164-like '+<digits>' (Indian national formats -> +91...); None if not a phone number."""
    from analyser.extract.entities import norm_phone as _np
    s = str(raw or "").strip()
    if not s:
        return None
    s = s.replace("tel:", "").strip()
    digits = re.sub(r"\D", "", s)
    if not 8 <= len(digits) <= 15 or re.search(r"[A-Za-z]", s):
        return None
    p = _np(s)
    if p and p.startswith("+"):
        return p
    if s.startswith("+"):
        return "+" + digits if digits[0] != "0" else None
    if digits.startswith("00") and 10 <= len(digits) - 2 <= 15:
        return "+" + digits[2:]
    if len(digits) == 10 and digits[0] in "6789":
        return "+91" + digits
    if len(digits) == 11 and digits[0] == "0" and digits[1] in "6789":
        return "+91" + digits[1:]
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return "+" + digits
    return p


def norm_email(raw) -> str | None:
    """Lower-case address; Gmail / Googlemail: dots and '+tag' in the local part are ignored by Google, so
    'Ravi.Mehta+x@googlemail.com' == 'ravimehta@gmail.com'."""
    s = str(raw or "").strip().strip("<>").lower()
    if s.startswith("mailto:"):
        s = s[7:]
    if not _EMAIL.match(s):
        return None
    local, _, dom = s.rpartition("@")
    if dom in ("gmail.com", "googlemail.com"):
        local = local.split("+", 1)[0].replace(".", "")
        dom = "gmail.com"
    return f"{local}@{dom}" if local else None


def norm_username(raw) -> str | None:
    s = unicodedata.normalize("NFKC", str(raw or "")).strip().lstrip("@").lower()
    s = re.sub(r"^https?://(www\.)?[^/]+/", "", s).strip("/")
    if not s or len(s) > 100 or " " in s:
        return None
    return s


def norm_name(s) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).casefold()
    s = "".join(" " if unicodedata.category(ch)[0] in "PSZC" else ch for ch in s)   # keep Indic vowel signs (Mn/Mc)
    return " ".join(s.split())


def name_key(s) -> str:
    """Spelling- and script-tolerant key of a name: each word -> Indian-name phonetic key (Devanagari words are
    transliterated first); words sorted so 'Mehta Ravi' == 'Ravi Mehta'."""
    from .fuzzy import deva_to_latin, indian_key
    out = []
    for w in norm_name(s).split():
        if re.search(r"[\u0900-\u097F]", w):
            w = deva_to_latin(w)
        if not re.fullmatch(r"[a-z]+", w or ""):
            continue
        if w in _HONORIFICS:
            continue
        k = indian_key(w)
        if k:
            out.append(k)
    return " ".join(sorted(out))


_HONORIFICS = frozenset("mr mrs ms miss dr shri sri smt kumari bhai bhaiya ji sir madam".split())


def norm_value(kind: str, raw) -> tuple[str, str] | None:
    """(value, display) for an identifier of a known kind, or None if it is not valid for that kind."""
    s = str(raw if raw is not None else "").strip()
    if not s:
        return None
    if kind == "phone":
        v = norm_phone(s)
    elif kind == "email":
        v = norm_email(s)
    elif kind == "whatsapp":
        m = _WA.match(s.lower())
        v = m.group(1) if m else (re.sub(r"\D", "", s) if re.fullmatch(r"\+?\d{8,15}", s) else None)
    elif kind == "upi":
        v = s.lower() if _UPI.match(s.lower()) else None
    elif kind == "bank_account":
        d = re.sub(r"[\s-]", "", s)
        v = d if re.fullmatch(r"\d{9,18}", d) else None
    elif kind == "imei":
        d = re.sub(r"\D", "", s)
        v = d[:14] if len(d) in (14, 15, 16) else None
    elif kind == "device":
        v = str(int(s)) if s.isdigit() else None
    elif kind == "custodian":
        v = " ".join(s.split())
    elif kind == "name":
        v = norm_name(s) or None
    elif kind in KINDS:
        v = norm_username(s)
    else:
        return None
    return (v, s) if v else None


def classify(raw, platform: str | None = None) -> tuple[str, str, str] | None:
    """Best reading of a free-form party string -> (kind, value, display); names -> None."""
    s = str(raw or "").strip()
    if not s or s.startswith("group:") or s in ("(device owner)", "(system)", "(unknown)"):
        return None
    low = s.lower()
    if _WA.match(low):
        r = norm_value("whatsapp", s)
        return ("whatsapp", r[0], s) if r else None
    if "@" in low and " " not in low:
        e = norm_email(low)
        if e:
            return "email", e, s
        if _UPI.match(low):
            return "upi", low, s
        return None
    if re.fullmatch(r"[+\d][\d \-().\u00a0]{6,}", s):
        p = norm_phone(s)
        return ("phone", p, s) if p else None
    if platform and platform in KINDS and platform not in ("phone", "email", "name", "device", "custodian"):
        u = norm_username(s)
        if u and (s.startswith("@") or re.fullmatch(r"[a-z0-9._]{3,40}", u)):
            return platform, u, s
    return None


def platform_of(*vals) -> str | None:
    for v in vals:
        t = str(v or "").lower()
        for needle, k in _PLATFORM:
            if needle in t:
                return k
    return None


def nkey(kind: str, value: str) -> str:
    return f"{kind}:{value}"


def split_key(key: str) -> tuple[str, str]:
    k, _, v = key.partition(":")
    return k, v


def comm_keys(kind: str, value: str) -> list[str]:
    """Strings that the `comms` table may hold for this identifier (sender / recipient values)."""
    if kind == "phone":
        return [value]
    if kind == "whatsapp":
        return ["+" + value, value + "@s.whatsapp.net"]
    if kind in ("email", "upi"):
        return [value]
    if kind in ("telegram", "signal", "instagram", "facebook", "twitter", "snapchat", "social"):
        return [value, "@" + value]
    return []


# ============================================================================ records
def _list(v) -> list:
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    return [v]


def _vals(d: dict, *keys) -> list:
    out = []
    for k in keys:
        for x in _list(d.get(k)):
            if isinstance(x, dict):
                x = x.get("value") or x.get("number") or x.get("address") or x.get("phone_number") or x.get("email")
            if x not in (None, ""):
                out.append(x)
    return out


def _names(d: dict) -> list[str]:
    out = []
    for k in ("name", "display_name", "wa_name", "nickname", "full_name", "business_name", "counterparty_name",
              "payee_name", "payer_name"):
        for x in _list(d.get(k)):
            if isinstance(x, str) and x.strip() and not re.fullmatch(r"[+\d][\d \-().]{6,}", x.strip()) and "@" not in x:
                out.append(" ".join(x.split())[:120])
    for x in _list(d.get("nicknames")):
        if isinstance(x, str) and x.strip():
            out.append(" ".join(x.split())[:120])
    return list(dict.fromkeys(out))


def record_identifiers(atype: str, d: dict) -> tuple[list[tuple[str, str, str]], list[str], str | None]:
    """Identifiers (kind, value, display), alias names and the record basis of one parsed record; basis None = the
    record does not link identifiers."""
    plat = platform_of(d.get("platform"), d.get("app"), d.get("service"), d.get("account_type"), d.get("source_label"))
    out: list[tuple[str, str, str]] = []

    def add(kind, raw):
        r = norm_value(kind, raw)
        if r:
            out.append((kind, r[0], r[1]))

    def add_any(raw, platform=None):
        c = classify(raw, platform)
        if c:
            out.append(c)

    if atype == "contact":
        for x in _vals(d, "phones", "phones_normalised", "phone", "number", "mobile"):
            add("phone", x)
        for x in _vals(d, "emails", "email"):
            add("email", x)
        jid = d.get("jid")
        if jid and _WA.match(str(jid).lower()):
            add("whatsapp", jid)
        for x in _vals(d, "ims"):
            add_any(x, plat)
        for la in _list(d.get("linked_apps")):
            if isinstance(la, dict):
                p2 = platform_of(la.get("app"))
                add_any(la.get("value"), p2)
        for k in ("username", "handle", "user_name"):
            if d.get(k):
                add_any(d[k], plat or "social")
        for k in ("user_id", "telegram_id", "uid"):
            if d.get(k) and plat:
                add(plat, f"id:{d[k]}")
        basis = "owner_card" if d.get("is_owner_card") else "contact_card"
        if d.get("kind") == "group":
            basis = None
        return list(dict.fromkeys(out)), _names(d), basis
    if atype == "social.account" or atype == "phone.account" or atype.startswith("account."):
        for x in _vals(d, "phone", "phones", "phone_number", "phone_numbers", "msisdn"):
            add("phone", x)
        for x in _vals(d, "email", "emails", "account_email"):
            add("email", x)
        for k in ("username", "user_name", "account_name", "handle", "screen_name"):
            if d.get(k):
                add_any(d[k], plat or "social")
        for k in ("user_id", "aci", "account_id", "uid"):
            if d.get(k) and plat:
                add(plat, f"id:{d[k]}")
        return list(dict.fromkeys(out)), _names(d), "account"
    if atype in ("phone.device", "device.info"):
        for x in _vals(d, "imei", "imeis"):
            add("imei", x)
        for x in _vals(d, "phone_numbers", "msisdn", "phone_number", "own_number"):
            add("phone", x)
        return list(dict.fromkeys(out)), [], "device_record"
    if atype == "finance.transaction":
        for k in ("counterparty_vpa", "vpa", "payee_vpa", "payer_vpa"):
            if d.get(k):
                add("upi", d[k])
        if d.get("counterparty_account"):
            add("bank_account", d["counterparty_account"])
        nm = [n for n in _names(d) if n != d.get("name")] or _names({"counterparty_name": d.get("counterparty_name")})
        return list(dict.fromkeys(out)), nm, None
    return [], [], None


RECORD_TYPES = ("contact", "social.account", "phone.account", "phone.device", "device.info", "finance.transaction")


# ============================================================================ graph
class Graph:
    def __init__(self):
        self.nodes: dict[str, dict] = {}                     # key -> {kind, value, display, items:set, evidence:set}
        self.edges: dict[tuple[str, str], dict] = {}         # (a, b) sorted -> {sources: [...], conf}
        self.aliases: dict[str, Counter] = defaultdict(Counter)
        self.alias_src: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
        self.card_names: dict[str, set] = defaultdict(set)   # key -> name keys seen in (non-owner) contact cards
        self.activity: Counter = Counter()                   # key -> comms rows
        self.shared: set[str] = set()
        self.devices: dict[str, dict] = {}                   # evidence id -> {label, custodian}
        self.records = 0

    def node(self, kind, value, display=None, item_id=None, ev=None, aid=None) -> str:
        k = nkey(kind, value)
        n = self.nodes.get(k)
        if n is None:
            n = self.nodes[k] = {"kind": kind, "value": value, "display": display or value, "items": set(),
                                 "evidence": set(), "arts": []}
        if item_id is not None:
            n["items"].add(item_id)
        if aid is not None and len(n["arts"]) < 100 and aid not in n["arts"]:
            n["arts"].append(aid)
        if ev is not None:
            n["evidence"].add(ev)
        return k

    def link(self, a: str, b: str, basis: str, src: dict):
        if a == b:
            return
        key = (a, b) if a < b else (b, a)
        e = self.edges.setdefault(key, {"sources": [], "_seen": set()})
        sig = (basis, src.get("item_id"), src.get("artifact_id"))
        if sig in e["_seen"]:
            return
        e["_seen"].add(sig)
        e["sources"].append({"basis": basis, **src})

    def adjacency(self) -> dict[str, list[tuple[str, str]]]:
        if getattr(self, "_adj", None) is None:
            adj: dict[str, list] = defaultdict(list)
            for key in self.edges:
                adj[key[0]].append(key)
                adj[key[1]].append(key)
            self._adj = adj
        return self._adj

    def finish(self, rejected_pairs: set):
        for k, names in self.card_names.items():
            if len(names) >= SHARED_NAMES:
                self.shared.add(k)
        for key, e in list(self.edges.items()):
            e.pop("_seen", None)
            if f"{key[0]}|{key[1]}" in rejected_pairs:
                e["rejected"] = True
            # independent records: one per (basis, source item)
            per: dict[tuple, float] = {}
            for s in e["sources"]:
                per[(s["basis"], s.get("item_id"))] = CONF[s["basis"]]
            q = 1.0
            for c in per.values():
                q *= (1 - c)
            e["conf"] = round(min(0.99, 1 - q), 3)
            e["bases"] = sorted({s["basis"] for s in e["sources"]})
            e["usable"] = not e.get("rejected") and not (
                set(e["bases"]) == {"contact_card"} and (key[0] in self.shared or key[1] in self.shared))
            e["sources"].sort(key=lambda s: (s["basis"], s.get("artifact_id") or 0))


def build(con: sqlite3.Connection, rejected_pairs: set | None = None) -> Graph:
    g = Graph()
    for ev, label, cust in con.execute(
            "SELECT e.id, e.label, c.name FROM evidence e LEFT JOIN custodians c ON c.id = e.custodian_id ORDER BY e.id"):
        g.devices[str(ev)] = {"label": label, "custodian": cust}
    q = (f"SELECT a.id, a.item_id, a.type, a.data, a.title, i.evidence_id FROM artifacts a JOIN items i ON i.id = a.item_id "
         f"WHERE a.type IN ({','.join('?' * len(RECORD_TYPES))}) OR a.type LIKE 'account.%' ORDER BY a.id")
    for aid, iid, atype, data, title, ev in con.execute(q, RECORD_TYPES):
        try:
            d = json.loads(data or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(d, dict):
            continue
        idents, names, basis = record_identifiers(atype, d)
        if not idents:
            continue
        g.records += 1
        src = {"artifact_id": aid, "item_id": iid, "evidence_id": ev, "type": atype, "title": (title or "")[:160]}
        keys = []
        for kind, value, disp in idents:
            keys.append(g.node(kind, value, disp, iid, ev, aid))
        for k in keys:
            for nm in names:
                g.aliases[k][nm] += 1
                g.alias_src[k][nm].add(atype)
            if atype == "contact" and basis == "contact_card":
                for nm in names[:1]:
                    nk = name_key(nm)
                    if nk:
                        g.card_names[k].add(nk.split(" ")[0])
        # derived links between an identifier and what it literally encodes
        for k in keys:
            kind, value = split_key(k)
            if kind == "whatsapp" and value.isdigit():
                p = norm_phone("+" + value)
                if p:
                    g.link(k, g.node("phone", p, p, iid, ev), "wa_jid", src)
            if kind == "upi":
                loc = value.split("@", 1)[0]
                if re.fullmatch(r"[6-9]\d{9}", loc):
                    g.link(k, g.node("phone", "+91" + loc, "+91" + loc, iid, ev), "upi_mobile", src)
        if basis in ("account", "device_record", "owner_card") and ev is not None:
            dk = g.node("device", str(ev), (g.devices.get(str(ev)) or {}).get("label") or f"Evidence {ev}", iid, ev)
            for k in keys:
                g.link(k, dk, basis, src)
        elif basis == "contact_card" and 2 <= len(keys) <= MAX_CARD_IDENTS:
            for k in keys[1:]:
                g.link(keys[0], k, basis, src)
    # aliases from e-mail headers (display name of an address)
    try:
        for addr, name, n in con.execute(
                "SELECT from_addr, from_name, COUNT(*) FROM emails WHERE from_addr <> '' AND from_name <> '' "
                "GROUP BY 1, 2"):
            e = norm_email(addr)
            if e and name and "@" not in name:
                k = g.node("email", e, addr)
                nm = " ".join(name.split())[:120]
                g.aliases[k][nm] += n
                g.alias_src[k][nm].add("email")
    except sqlite3.OperationalError:
        pass
    # activity: communications rows per identifier
    try:
        rows = con.execute("SELECT x, COUNT(*) FROM (SELECT sender x FROM comms UNION ALL SELECT recipient FROM comms) "
                           "GROUP BY x").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for raw, n in rows:
        c = classify(raw)
        if c:
            g.activity[nkey(c[0], c[1])] += n
    for k in list(g.activity):
        kind, value = split_key(k)
        if k not in g.nodes and kind in ("phone", "email", "whatsapp"):
            g.node(kind, value, value)
    g.finish(rejected_pairs or set())
    return g


# ============================================================================ cache
_lock = threading.Lock()
_cache: dict[str, tuple[tuple, Graph]] = {}


def _version(con) -> tuple:
    def one(sql):
        try:
            return tuple(con.execute(sql).fetchone())
        except sqlite3.OperationalError:
            return ()
    return (VERSION, one("SELECT COUNT(*), MAX(id) FROM artifacts"), one("SELECT COUNT(*), MAX(id) FROM comms"),
            one("SELECT COUNT(*) FROM emails"), one("SELECT COUNT(*), MAX(at) FROM person_rejections"),
            one("SELECT COUNT(*) FROM evidence"))


def graph(con) -> Graph:
    db = con.execute("PRAGMA database_list").fetchone()[2] or str(id(con))
    ver = _version(con)
    with _lock:
        hit = _cache.get(db)
        if hit and hit[0] == ver:
            return hit[1]
    rej = {r[0][5:] for r in con.execute("SELECT sig FROM person_rejections WHERE kind = 'pair'")}
    g = build(con, rej)
    with _lock:
        _cache[db] = (ver, g)
    return g


# ============================================================================ clusters
class _UF:
    def __init__(self):
        self.p: dict[str, str] = {}

    def find(self, x):
        p = self.p.setdefault(x, x)
        while p != self.p[p]:
            self.p[p] = self.p[self.p[p]]
            p = self.p[p]
        self.p[x] = p
        return p

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                ra, rb = rb, ra
            self.p[ra] = rb


def clusters(g: Graph, min_conf: float = DEFAULT_MIN_CONF) -> list[list[str]]:
    uf = _UF()
    for (a, b), e in g.edges.items():
        if e["usable"] and e["conf"] >= min_conf:
            uf.union(a, b)
    groups: dict[str, list[str]] = defaultdict(list)
    for k in uf.p:
        groups[uf.find(k)].append(k)
    return [sorted(v) for v in groups.values() if len(v) >= 2]


def spanning_edges(g: Graph, members: list[str], min_conf: float) -> list[tuple[str, str, dict]]:
    """Maximum-confidence spanning tree of a cluster (Kruskal; ties by key, deterministic)."""
    ms = set(members)
    adj = g.adjacency()
    seen = set()
    cand = []
    for m in members:
        for key in adj.get(m, ()):
            if key in seen:
                continue
            seen.add(key)
            a, b = key
            e = g.edges[key]
            if a in ms and b in ms and e["usable"] and e["conf"] >= min_conf:
                cand.append((e["conf"], a, b, e))
    cand.sort(key=lambda x: (-x[0], x[1], x[2]))
    uf = _UF()
    out = []
    for _c, a, b, e in cand:
        if uf.find(a) != uf.find(b):
            uf.union(a, b)
            out.append((a, b, e))
    return out


def sig_of(*parts) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:32]


def top_aliases(g: Graph, keys, n: int = 8) -> list[dict]:
    c: Counter = Counter()
    srcs: dict[str, set] = defaultdict(set)
    for k in keys:
        for nm, cnt in g.aliases.get(k, {}).items():
            c[nm] += cnt
            srcs[nm] |= g.alias_src[k][nm]
    return [{"name": nm, "count": cnt, "sources": sorted(srcs[nm])}
            for nm, cnt in sorted(c.items(), key=lambda x: (-x[1], x[0].lower()))[:n]]


def describe_source(g: Graph, s: dict) -> str:
    dev = g.devices.get(str(s.get("evidence_id"))) or {}
    where = dev.get("label") or f"evidence {s.get('evidence_id')}"
    return f"{BASIS_LABEL[s['basis']]}: {s.get('title') or s.get('type')} (artifact {s.get('artifact_id')}, {where})"


def node_public(g: Graph, k: str, assigned: dict | None = None) -> dict:
    n = g.nodes.get(k)
    kind, value = split_key(k)
    disp = n["display"] if n else value
    if kind == "device":
        dv = g.devices.get(value) or {}
        disp = f"{dv.get('label') or 'Evidence ' + value}" + (f" ({dv['custodian']})" if dv.get("custodian") else "")
    out = {"key": k, "kind": kind, "kind_label": KIND_LABEL.get(kind, kind), "value": value, "display": disp,
           "activity": g.activity.get(k, 0), "records": len(n["items"]) if n else 0, "shared": k in g.shared}
    if assigned is not None and k in assigned:
        out["person_id"] = assigned[k]
    return out


def edge_public(g: Graph, a: str, b: str, e: dict, limit: int = 6) -> dict:
    return {"a": a, "b": b, "conf": e["conf"], "bases": e["bases"], "basis_labels": [BASIS_LABEL[x] for x in e["bases"]],
            "records": len(e["sources"]), "rejected": bool(e.get("rejected")),
            "explain": [describe_source(g, s) for s in e["sources"][:limit]],
            "sources": [{k: s.get(k) for k in ("basis", "artifact_id", "item_id", "evidence_id", "type", "title")}
                        for s in e["sources"][:limit]]}


def strength(conf: float) -> str:
    return "strong" if conf >= 0.9 else "good" if conf >= 0.75 else "moderate"
