"""Table-kind detection and field mapping for unknown app databases (rules + scores, no ML).

``detect_db(path, ctx)`` profiles every user table of a SQLite file (bounded sample), finds foreign keys by value
overlap (and declared FKs), assigns column ROLES (time, message text, sender, phone number, latitude ...) from the
column profiles and the column names, scores each table against the kinds chat / call / contact / location / web /
transaction, and returns one CANDIDATE per table whose best kind reaches ``THRESHOLD``:

    {table, kind, confidence (0..1), mapping (see app_finder contract), reasons [str], row_count, app_guess,
     profile {table, row_count, sampled, columns [...]}, joins_found [...], scores {kind: score}}

Every number in ``confidence`` comes from the additive rules below and every rule that fired is listed in
``reasons`` in plain words: an examiner can see why a table was proposed. It is an investigative aid, never
evidence; nothing is stored as an artifact until the examiner accepts a candidate.
"""
from __future__ import annotations

import re
import sqlite3
import time

from . import profile as P

THRESHOLD = 0.45
TIME_BUDGET = 8.0            # seconds per database (profiling + FK checks); remaining tables are skipped (reported)
FK_MAX_VALUES = 200
FK_MIN_OVERLAP = 0.8
FK_MAX_UNINDEXED_ROWS = 200_000
KINDS = ("chat", "call", "contact", "location", "web", "transaction", "other")

# ------------------------------------------------------------------ names
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _strip_z(name) -> str:
    name = str(name or "")
    if re.match(r"^Z[A-Z][A-Z0-9_]*$", name):
        return name[1:]                   # Core Data: ZMESSAGE / ZTEXT -> MESSAGE / TEXT
    return name


def tokens(name: str) -> set:
    name = _strip_z(name)
    s = _CAMEL.sub("_", name)
    toks = {t for t in re.split(r"[^A-Za-z0-9]+", s.lower()) if t}
    out = set(toks)
    for t in toks:
        if len(t) > 3 and t.endswith("ies"):
            out.add(t[:-3] + "y")
        elif len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
            out.add(t[:-1])
    out.add(re.sub(r"[^a-z0-9]", "", s.lower()))
    return out


ROLE_HINTS = {
    "ts": {"date", "time", "timestamp", "ts", "created", "sent", "received", "datetime", "when", "epoch", "start",
           "begin", "visit", "visited", "stamp", "createdat", "sentat", "msgtime", "txntime", "at", "recorded", "fix"},
    "ts_weak": {"updated", "modified", "expire", "expires", "expiry", "deleted", "read", "seen", "sync", "synced",
                "edit", "edited", "last", "lastseen", "end", "ended", "birthday", "dob", "ttl", "until", "due"},
    "text": {"body", "text", "message", "msg", "content", "snippet", "caption", "note", "notes", "remark", "remarks",
             "comment", "description", "desc", "memo", "msgtext", "messagetext", "txt", "payload_text"},
    "sender": {"sender", "from", "author", "src", "source", "by", "speaker", "creator", "poster", "fromuser",
               "senderid", "fromid", "authorid", "uid", "userid", "user", "owner"},
    "recipient": {"recipient", "to", "receiver", "target", "dest", "destination", "toid", "touser", "recipientid",
                  "receiverid"},
    "conversation": {"thread", "conversation", "chat", "room", "dialog", "dialogue", "channel", "group", "convo",
                     "session", "conv", "threadid", "chatid", "roomid", "dialogid", "conversationid", "peer", "remote",
                     "jid", "keyremotejid"},
    "direction": {"direction", "dir", "fromme", "from_me", "isfromme", "outgoing", "isoutgoing", "incoming",
                  "isincoming", "issent", "sent", "ismine", "mine", "isself", "self", "box", "folder", "msgbox",
                  "type", "msgtype", "calltype", "io", "inout", "isout", "isin", "inbound", "outbound", "isreceived",
                  "received", "send", "issend", "mode", "kind", "txntype", "drcr", "crdr", "flow", "status", "out",
                  "originated", "isoriginator", "initiated", "dialed", "outgoingcall"},
    "number": {"number", "phone", "mobile", "msisdn", "address", "tel", "telephone", "contactno", "caller", "callee",
               "num", "phoneno", "mobileno", "cell", "e164", "phonenumber", "mobilenumber", "dialed", "dialled"},
    "name": {"name", "display", "displayname", "nickname", "nick", "fullname", "contactname", "alias", "firstname",
             "first", "username", "title", "label", "profilename", "screenname"},
    "email": {"email", "mail", "emailid", "emailaddress"},
    "duration": {"duration", "dur", "length", "secs", "seconds", "talk", "calltime", "elapsed", "callduration",
                 "durationsec", "durationms", "talktime"},
    "url": {"url", "link", "href", "uri", "address", "page", "pageurl", "weburl", "site"},
    "title": {"title", "pagetitle", "subject", "name", "heading"},
    "lat": {"lat", "latitude", "latitudee6", "late6", "late7", "y"},
    "lon": {"lon", "lng", "long", "longitude", "longitudee6", "lone6", "lnge6", "lone7", "lnge7", "x"},
    "amount": {"amount", "amt", "price", "value", "total", "balance", "fee", "inr", "rs", "sum", "principal", "emi",
               "paid", "debit", "credit", "charge", "charges", "fare", "cost", "payable", "due", "outstanding",
               "loanamount", "txnamount", "money", "stake", "bet", "wager", "payout", "winnings"},
    "counterparty": {"payee", "payer", "merchant", "counterparty", "beneficiary", "vpa", "upi", "upiid", "receiver",
                     "sender", "party", "lender", "borrower", "account", "accountno", "accno", "bank", "to", "from",
                     "name", "payeename", "payername", "merchantname", "partyname"},
    "media": {"media", "file", "filename", "path", "filepath", "attachment", "image", "photo", "thumb", "localpath",
              "mediapath", "attach", "video", "audio", "voice", "document", "mediaurl", "fileuri"},
    "accuracy": {"accuracy", "acc", "hacc", "precision", "radius", "speed", "altitude", "alt", "bearing"},
    "visits": {"visitcount", "visits", "visit", "typed", "typedcount", "hits", "frequency"},
}
TABLE_HINTS = {
    "chat": {"message", "msg", "chat", "sms", "conversation", "im", "dm", "chatmessage", "messages", "inbox", "mail",
             "comment", "reply", "post", "thread"},
    "call": {"call", "calllog", "voip", "dial", "dialer", "calls", "callhistory", "recent", "recents"},
    "contact": {"contact", "user", "friend", "people", "person", "addressbook", "member", "buddy", "profile",
                "participant", "account", "customer", "phonebook", "roster"},
    "location": {"location", "gps", "position", "track", "trip", "geo", "fix", "coordinate", "place", "route",
                 "waypoint", "geofence", "trackpoint", "loc"},
    "web": {"history", "visit", "url", "browse", "browsing", "bookmark", "tab", "page", "web", "site"},
    "other": {"note", "notes", "memo", "diary", "journal", "draft", "post", "status", "story", "feed", "reminder",
              "todo", "task", "entry"},
    "transaction": {"transaction", "txn", "payment", "loan", "emi", "wallet", "ledger", "transfer", "order", "recharge",
                    "bet", "wager", "deposit", "withdrawal", "repayment", "passbook", "statement", "invoice", "bill",
                    "credit", "debit", "trade"},
}
NEG_TABLE = {"cache", "analytics", "event", "events", "log", "logs", "config", "setting", "settings", "pref", "prefs",
             "preference", "preferences", "metadata", "meta", "kv", "keyvalue", "property", "properties", "http",
             "request", "response", "crash", "tracking", "telemetry", "queue", "job", "jobs", "migration", "stat",
             "stats", "metric", "metrics", "experiment", "flag", "flags", "feature", "ab", "temp", "tmp", "token",
             "tokens", "session_cache", "etag", "pending", "outbox_queue", "sync", "worker", "workspec", "dependency"}
PEOPLE_TABLE = {"player", "borrower", "driver", "rider", "seller", "buyer", "agent", "user", "contact", "member", "people", "person", "account", "profile", "friend", "participant",
                "handle", "jid", "peer", "customer", "buddy", "sender", "author", "roster", "address", "recipient",
                "party", "payee", "beneficiary"}
CONV_TABLE = {"post", "topic", "match", "thread", "conversation", "chat", "room", "dialog", "dialogue", "channel", "group", "session", "convo",
              "inbox", "chatroom"}
PEOPLE_COL = {"sender", "from", "author", "user", "by", "owner", "creator", "peer", "contact", "member",
              "participant", "to", "recipient", "receiver", "caller", "customer", "handle", "jid", "friend", "buddy",
              "uid", "src", "target", "dest", "party", "payee", "payer", "beneficiary", "remote", "address"}
CONV_COL = {"post", "topic", "match", "thread", "conversation", "conv", "chat", "room", "dialog", "dialogue", "channel", "group", "session",
            "convo"}
ID_TOKENS = {"id", "row", "key", "fk", "ref", "no", "num", "uid", "jid", "uuid", "pk", "rowid", "idx"}
SELF_FLAG = {"isself", "isme", "self", "me", "isowner", "owner", "iscurrentuser", "isuser", "mine", "ismine",
             "islocal", "local", "isaccountowner", "myself"}


def has_word(name: str, words: set) -> bool:
    """Token match, or a long word inside a compound name (chatsession, userprofile)."""
    toks = tokens(name)
    if toks & words:
        return True
    flat = re.sub(r"[^a-z]", "", _strip_z(name).lower())
    return any(len(w) >= 4 and w in flat for w in words)


def hint(name: str, role: str) -> bool:
    toks = tokens(name)
    if toks & ROLE_HINTS[role]:
        return True
    flat = re.sub(r"[^a-z]", "", _strip_z(name).lower())
    return any(len(w) >= 6 and flat.startswith(w) for w in ROLE_HINTS[role])     # sendername, durationsec


def table_hint(name: str, kind: str) -> bool:
    return bool(tokens(name) & TABLE_HINTS[kind])


def neg_table(name: str) -> bool:
    return bool(tokens(name) & NEG_TABLE)


def tag(p: dict, t: str) -> float:
    return p.get("tags", {}).get(t, 0.0)


def nonnull(p: dict) -> float:
    return 1.0 - p.get("null_pct", 0.0)


# ------------------------------------------------------------------ keys / foreign keys
def _norm_key(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return str(int(v))
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else repr(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).hex()
    return str(v)


def key_columns(prof: dict) -> list[str]:
    """Columns of a table other tables may reference: declared PK, unique id-like columns, or the implicit rowid."""
    out = []
    int_pk = False
    for c in prof["columns"]:
        toks = tokens(c["name"])
        uniq = c["distinct_ratio"] >= 0.98 and c["null_pct"] < 0.05 and c["distinct"] >= 2
        if c["pk"]:
            out.append(c["name"])
            if "INT" in c["decl"]:
                int_pk = True
        elif uniq and (toks & {"id", "uuid", "jid", "key", "guid", "uid", "serverid", "remoteid", "rawstring",
                                "address", "phone", "number", "username", "email"} or c["name"].lower().endswith("id")):
            out.append(c["name"])
    if prof.get("rowid") and not int_pk:
        out.append("rowid")
    return out


def _col_values(prof: dict, col: str) -> list:
    names = prof.get("_names") or []
    if col not in names:
        return []
    i = names.index(col) + 1
    vals = []
    seen = set()
    for r in prof.get("_rows") or []:
        v = r[i]
        if v is None or v == "" or v in (0, -1) or isinstance(v, (bytes, float)):
            continue
        k = _norm_key(v)
        if k not in seen:
            seen.add(k)
            vals.append(v)
            if len(vals) >= FK_MAX_VALUES:
                break
    return vals


def _fk_hinted(col: str, own_table: str, ref_table: str, ref_key: str) -> str | None:
    ct, rt = tokens(col), tokens(ref_table)
    stem = {t for t in ct if t not in ID_TOKENS and len(t) > 1}
    stem.discard(re.sub(r"[^a-z0-9]", "", col.lower()))
    for s in stem:
        base = re.sub(r"(id|_id|rowid|key)$", "", s)
        if base and len(base) > 2 and (base in rt or any(r.startswith(base) for r in rt)):
            return f"column name '{col}' matches table '{ref_table}'"
    words = stem | ct | {re.sub(r"(id|rowid)$", "", t) for t in ct}
    if words & PEOPLE_COL and has_word(ref_table, PEOPLE_TABLE):
        return f"'{col}' names a person and '{ref_table}' holds people"
    if words & CONV_COL and has_word(ref_table, CONV_TABLE):
        return f"'{col}' names a conversation and '{ref_table}' holds conversations"
    if col.lower() == ref_key.lower() and ref_key.lower() not in ("id", "_id", "rowid"):
        return f"same column name '{col}'"
    return None


DIRECTION_FLAG_TOKENS = {"fromme", "isfromme", "outgoing", "isoutgoing", "issent", "ismine", "mine", "isself", "isout",
                         "issend", "outbound", "out", "originated", "isoriginator", "incoming", "isincoming",
                         "isreceived", "isin", "inbound", "direction", "dir", "io", "inout"}


def is_flag(c: dict) -> bool:
    """A 0/1 / true/false column (is_from_me, from_me, outgoing ...): a DIRECTION / state flag, never a party or a
    foreign key, even when its values happen to match ids 0/1 of another table."""
    vals = c.get("values")
    if vals is not None and vals and {str(v).strip().lower() for v, _n in vals if v is not None} <= \
            {"0", "1", "true", "false"}:
        return True
    if tokens(c["name"]) & DIRECTION_FLAG_TOKENS and c.get("distinct", 99) <= 3:
        return True
    return False


def find_joins(con, profs: dict, deadline: float) -> dict:
    """{table: [{column, ref_table, ref_key, overlap, declared, why}]} for value-overlap / declared foreign keys."""
    keys = {t: key_columns(p) for t, p in profs.items()}
    out: dict = {}
    for t in sorted(profs):
        p = profs[t]
        declared = {(f["column"], f["ref_table"]): f.get("ref_key") for f in p.get("fks") or []}
        own_keys = set(keys[t]) - {"rowid"}
        for c in p["columns"]:
            if time.monotonic() > deadline:
                return out
            if c["pk"] or c["name"] in own_keys and c["name"].lower() in ("id", "_id"):
                continue
            if is_flag(c):
                continue
            ty = c["types"]
            if ty["int"] + ty["text"] < 0.8 * max(1, sum(ty.values())):
                continue
            vals = None
            best = None
            for u in sorted(profs):
                if u == t:
                    continue
                for k in keys[u]:
                    dk = declared.get((c["name"], u))
                    is_decl = (c["name"], u) in declared and (dk in (None, k) or (dk is None and k != "rowid"))
                    why = "declared foreign key" if is_decl else _fk_hinted(c["name"], t, u, k)
                    if not why:
                        continue
                    if vals is None:
                        vals = _col_values(p, c["name"])
                    if not vals:
                        break
                    up = profs[u]
                    indexed = k == "rowid" or any(cc["name"] == k and cc["pk"] for cc in up["columns"])
                    if not indexed and up["row_count"] > FK_MAX_UNINDEXED_ROWS:
                        continue
                    ov = _overlap(con, u, k, vals)
                    if ov is None:
                        continue
                    if ov >= FK_MIN_OVERLAP or (is_decl and ov > 0):
                        cand = (round(ov, 3), 1 if is_decl else 0, len(vals), u, k, why)
                        if best is None or cand[:2] > best[:2]:
                            best = cand
            if best:
                out.setdefault(t, []).append({"column": c["name"], "ref_table": best[3], "ref_key": best[4],
                                              "overlap": best[0], "declared": bool(best[1]), "why": best[5],
                                              "values_checked": best[2]})
    return out


def _overlap(con, table: str, key: str, vals: list) -> float | None:
    kexpr = "rowid" if key == "rowid" else P.q(key)
    try:
        n = 0
        for i in range(0, len(vals), 100):
            part = vals[i:i + 100]
            qm = ",".join("?" * len(part))
            n += con.execute(f"SELECT count(DISTINCT {kexpr}) FROM {P.q(table)} WHERE {kexpr} IN ({qm})", part).fetchone()[0]
        return min(1.0, n / len(vals))
    except sqlite3.Error:
        return None


# ------------------------------------------------------------------ roles
def ts_score(c: dict) -> float:
    ts = c.get("ts")
    if not ts or c["pk"]:
        return 0.0
    s = ts["fraction"] * nonnull(c)
    if hint(c["name"], "ts"):
        s *= 1.2
    if hint(c["name"], "ts_weak") and not hint(c["name"], "ts"):
        s *= 0.75
    if c["distinct_ratio"] < 0.05 and c["distinct"] < 3:
        s *= 0.3
    return min(1.0, s)


def text_score(c: dict) -> float:
    t = c.get("tags", {})
    js = t.get("json_text", 0) >= 0.5
    if (t.get("json", 0) > 0.5 and not js) or t.get("url", 0) > 0.5 or t.get("phone", 0) > 0.5 or \
            t.get("email", 0) > 0.5:
        return 0.0
    prose, word = t.get("prose", 0.0), t.get("word", 0.0)
    if js:
        prose, word = t.get("json_prose", 0.0), t.get("json_word", 0.0)
    if prose + word < 0.25:
        return 0.0
    avg = (c.get("len") or {}).get("avg", 20 if js else 0)
    words = (c.get("words") or {}).get("avg", 0)
    s = (prose + 0.5 * word) * min(1.0, avg / 14.0) * nonnull(c) ** 0.5
    if t.get("name", 0) > 0.5 and words <= 3:
        s *= 0.35
    if c["distinct"] < 8:
        s *= 0.5
    if c.get("len") and c["len"].get("sd", 0) < 1.5 and avg < 30:
        s *= 0.6                       # constant-length strings: codes / labels, not messages
    if hint(c["name"], "text"):
        s = s * 1.3 + 0.05
    return min(1.0, s)


def frac(c: dict, *tags) -> float:
    t = c.get("tags", {})
    return min(1.0, sum(t.get(x, 0.0) for x in tags)) * nonnull(c) ** 0.3


def name_score(c: dict) -> float:
    s = frac(c, "name")
    if c.get("values") is not None and c["distinct_ratio"] < 0.2:
        s *= 0.2                          # a handful of repeated values: an enum / status, not names
    if hint(c["name"], "name"):
        s = s * 1.3 + (0.1 if frac(c, "prose", "word") > 0.5 else 0)
    if (c.get("words") or {}).get("avg", 0) > 4:
        s *= 0.3
    return min(1.0, s)


def number_score(c: dict) -> float:
    s = frac(c, "phone")
    if hint(c["name"], "number"):
        s *= 1.2
    return min(1.0, s)


def ident_score(c: dict) -> float:
    """Any identifier of a person / account: phone, e-mail, JID, UPI handle, username handle."""
    return min(1.0, max(number_score(c), frac(c, "email"), frac(c, "jid"), frac(c, "upi") * 0.9,
                        frac(c, "handle") * 0.7))


def duration_score(c: dict) -> float:
    if c.get("ts") or c["pk"] or not c.get("num"):
        return 0.0
    n = c["num"]
    if n["min"] < 0:
        return 0.0
    if hint(c["name"], "duration"):
        return 0.9
    return 0.0


def amount_score(c: dict) -> float:
    if c.get("ts") or c["pk"]:
        return 0.0
    t = c.get("tags", {})
    money_txt = t.get("money", 0) if t.get("text", 0) > 0.5 else 0
    if money_txt > 0.6:
        return 0.9
    if not hint(c["name"], "amount"):
        return 0.0
    if t.get("money", 0) + t.get("money_int", 0) + t.get("zero", 0) + t.get("negative", 0) > 0.7:
        return 0.85
    return 0.0


def coord_cols(profs_cols: list[dict]) -> tuple[dict | None, dict | None, float, str]:
    """(lat column, lon column, scale divisor, reason)."""
    best = None
    for la in profs_cols:
        for lo in profs_cols:
            if la is lo:
                continue
            lh, oh = hint(la["name"], "lat"), hint(lo["name"], "lon")
            # decimal degrees
            dl, do = frac(la, "lat"), frac(lo, "lon")
            if lh and oh and la.get("num") and lo.get("num") and la["types"]["float"] and \
                    abs(la["num"]["min"]) <= 90 and abs(la["num"]["max"]) <= 90 and \
                    abs(lo["num"]["min"]) <= 180 and abs(lo["num"]["max"]) <= 180 and la["distinct"] > 1:
                dl = do = max(dl, do, 0.85)       # named lat / lon in range, even with few decimals
            if dl > 0.8 and do > 0.8 and (lh and oh or (la.get("num") and lo.get("num"))):
                sc = (dl + do) / 2 + (0.3 if lh and oh else 0)
                if not (lh and oh):
                    # unnamed decimal pairs: both must vary and lie inside the ranges
                    if not (la.get("distinct", 0) > 2 and lo.get("distinct", 0) > 2):
                        continue
                    sc -= 0.25
                if best is None or sc > best[0]:
                    best = (sc, la, lo, 1.0, "decimal degrees")
            if lh and oh and la.get("num") and lo.get("num") and la["types"]["int"] > 0:
                ml = max(abs(la["num"]["min"]), abs(la["num"]["max"]))
                mo = max(abs(lo["num"]["min"]), abs(lo["num"]["max"]))
                for scale in (1e6, 1e7):
                    if 0.5 <= ml / scale <= 90 and 0.5 <= mo / scale <= 180:
                        sc = 1.0
                        if best is None or sc > best[0]:
                            best = (sc, la, lo, scale, f"fixed-point integers (degrees x {scale:.0e})")
                        break
    if best is None:
        return None, None, 1.0, ""
    return best[1], best[2], best[3], best[4]


def direction_of(c: dict, kind: str) -> dict | None:
    """{"column", "outgoing": [...], "missed": [...]?, "why", "certain"} from a flag / type column."""
    if c["pk"] or c.get("distinct", 99) > 8 or not c.get("values"):
        return None
    toks = tokens(c["name"])
    if not toks & ROLE_HINTS["direction"]:
        return None
    vals = [v for v, _n in c["values"]]
    low = {str(v).strip().lower(): v for v in vals if v is not None}
    out_words = {"out", "outgoing", "sent", "send", "o", "s", "outbound", "me", "self", "dialed", "dialled", "debit",
                 "dr", "paid", "sent_message", "outgoing_call", "mo"}
    in_words = {"in", "incoming", "received", "receive", "r", "i", "inbound", "inbox", "credit", "cr", "mt",
                "incoming_call"}
    missed_words = {"missed", "miss", "rejected", "declined", "unanswered", "missed_call"}
    flag_out = toks & {"fromme", "isfromme", "outgoing", "isoutgoing", "issent", "sent", "ismine", "mine", "isself",
                       "self", "isout", "send", "issend", "outbound", "out", "originated", "isoriginator",
                       "initiated", "dialed", "outgoingcall"}
    flag_in = toks & {"incoming", "isincoming", "isreceived", "received", "isin", "inbound"}
    if set(low) <= {"0", "1", "true", "false"}:
        if flag_out:
            return {"column": c["name"], "outgoing": [_jsonable(low.get("1", low.get("true", 1)))],
                    "why": f"'{c['name']}' is a 0/1 flag for outgoing", "certain": True}
        if flag_in:
            return {"column": c["name"], "outgoing": [_jsonable(low.get("0", low.get("false", 0)))],
                    "why": f"'{c['name']}' is a 0/1 flag for incoming (0 = outgoing)", "certain": True}
        if toks & {"direction", "dir", "io", "inout"}:
            return {"column": c["name"], "outgoing": [_jsonable(low.get("1", 1))],
                    "why": f"'{c['name']}' 0/1 direction flag: 1 ASSUMED to be outgoing - check", "certain": False}
        return None
    o = [v for k, v in low.items() if k in out_words or k.startswith("out") or k.startswith("sent")]
    m = [v for k, v in low.items() if k in missed_words]
    i = [v for k, v in low.items() if k in in_words or k.startswith("in") or k.startswith("recei")]
    if o and (i or m):
        d = {"column": c["name"], "outgoing": [_jsonable(v) for v in o],
             "why": f"'{c['name']}' values {', '.join(repr(v) for v in sorted(map(str, o)))} read as outgoing",
             "certain": True}
        if m:
            d["missed"] = [_jsonable(v) for v in m]
        return d
    ints = {k for k in low if re.fullmatch(r"-?\d+", k)}
    if ints == set(low) and {"1", "2"} <= ints and ints <= {"1", "2", "3", "4", "5", "6", "7", "0"} and \
            toks & {"type", "msgtype", "calltype", "box", "msgbox", "direction", "dir", "folder", "mode", "kind"}:
        d = {"column": c["name"], "outgoing": [_jsonable(low["2"])],
             "why": f"'{c['name']}' uses 1/2 codes: Android convention 1 = incoming, 2 = outgoing ASSUMED - check",
             "certain": False}
        if kind == "call" and "3" in ints:
            d["missed"] = [_jsonable(low["3"])]
            d["why"] += "; 3 = missed"
        return d
    return None


def _jsonable(v):
    if isinstance(v, dict):
        return None
    return v


# ------------------------------------------------------------------ joins -> display
def display_cols(prof: dict) -> list[str]:
    """Best human-readable columns of a referenced table: [name] + [identifier] (or a title / subject)."""
    cols = [c for c in prof["columns"] if not c["pk"]]
    if not cols:
        return []
    nm = max(cols, key=lambda c: round(name_score(c), 3))
    idc = max(cols, key=lambda c: round(ident_score(c), 3))
    out = []
    if name_score(nm) >= 0.4:
        out.append(nm["name"])
    if ident_score(idc) >= 0.5 and idc["name"] not in out:
        out.append(idc["name"])
    if not out:
        tt = [c for c in cols if hint(c["name"], "title") and frac(c, "prose", "word", "name") > 0.3]
        if tt:
            out.append(tt[0]["name"])
    return out


def self_ids(con, prof: dict, key: str) -> tuple[list, str] | None:
    """Ids of the device owner's own row in a people table (a 0/1 'is_self' / 'is_me' style column)."""
    for c in prof["columns"]:
        if tokens(c["name"]) & SELF_FLAG and c.get("values") and {str(v) for v, _ in c["values"]} <= {"0", "1"}:
            kexpr = "rowid" if key == "rowid" else P.q(key)
            try:
                ids = [r[0] for r in con.execute(f"SELECT {kexpr} FROM {P.q(prof['table'])} WHERE {P.q(c['name'])}=1 "
                                                 f"ORDER BY 1 LIMIT 5")]
            except sqlite3.Error:
                return None
            if ids:
                return ids, c["name"]
    return None


# ------------------------------------------------------------------ classification
def classify_table(con, prof: dict, profs: dict, joins: dict) -> dict | None:
    t = prof["table"]
    cols = prof["columns"]
    if not cols:
        return None
    jl = joins.get(t, [])
    jmap = {j["column"]: j for j in jl}
    reasons: dict = {k: [] for k in KINDS}
    score = {k: 0.0 for k in KINDS}
    neg = neg_table(t)

    def add(k, pts, why):
        score[k] += pts
        reasons[k].append(why)

    # --- roles
    ts_c = max(cols, key=lambda c: (round(ts_score(c), 3), hint(c["name"], "ts")))
    ts_ok = ts_score(ts_c) >= 0.5
    text_c = max(cols, key=lambda c: round(text_score(c), 3))
    tx = text_score(text_c)
    people_joins = [j for j in jl if j["display"] and has_word(j["ref_table"], PEOPLE_TABLE)]
    conv_joins = [j for j in jl if has_word(j["ref_table"], CONV_TABLE) or tokens(j["column"]) & CONV_COL]

    def best(role_fn, exclude=(), min_s=0.5, hint_role=None):
        cands = [c for c in cols if c["name"] not in exclude]
        if not cands:
            return None
        c = max(cands, key=lambda c: (round(role_fn(c), 3) + (0.2 if hint_role and hint(c["name"], hint_role) else 0)))
        return c if role_fn(c) >= min_s else None

    def colrole(role, exclude=()):
        """Column whose name says ``role`` and that holds people (join to a people table, or identifiers / names)."""
        out = None
        for c in cols:
            if c["name"] in exclude or c["pk"] or is_flag(c):
                continue
            if not hint(c["name"], role):
                continue
            j = jmap.get(c["name"])
            ok = (j is not None and j["display"]) or ident_score(c) >= 0.5 or frac(c, "name") >= 0.5 or \
                (j is not None and role == "conversation")
            if role == "conversation" and not ok and (c["types"]["int"] or c["types"]["text"]) and \
                    c["distinct_ratio"] < 0.9:
                ok = True
            if ok:
                rank = (1 if j is not None else 0, ident_score(c))
                if out is None or rank > out[0]:
                    out = (rank, c)
        return out[1] if out else None

    if ts_ok:
        why_ts = f"column '{ts_c['name']}': {fmt_label(ts_c['ts']['format'])} times in {pct(ts_c['ts']['fraction'])} " \
                 f"of sampled values" + (f" ({ts_c['ts'].get('min', '')[:10]} .. {ts_c['ts'].get('max', '')[:10]})"
                                          if ts_c["ts"].get("min") else "")
    # ---------------- chat
    sender_c = colrole("sender", exclude={text_c["name"]})
    recip_c = colrole("recipient", exclude={text_c["name"], sender_c["name"] if sender_c else ""})
    conv_c = colrole("conversation", exclude={text_c["name"], sender_c["name"] if sender_c else "",
                                              recip_c["name"] if recip_c else ""})
    if conv_c is None and conv_joins:
        conv_c = next((c for c in cols if c["name"] == conv_joins[0]["column"]), None)
    if sender_c is None and people_joins:
        sender_c = next((c for c in cols if c["name"] == people_joins[0]["column"] and c is not conv_c), None)
    if sender_c is None and conv_c is None and recip_c is None and tx >= 0.3:
        # SMS-style: one identifier column = the other party of every message
        pc = max((c for c in cols if c is not text_c and not c["pk"]), key=lambda c: round(ident_score(c), 3),
                 default=None)
        if pc is not None and ident_score(pc) >= 0.6:
            conv_c = pc
    dir_chat = next((d for d in (direction_of(c, "chat") for c in cols) if d), None)
    media_c = best(lambda c: frac(c, "media") + (0.3 if hint(c["name"], "media") and frac(c, "path", "url",
                                                                                         "media") > 0.2 else 0),
                   min_s=0.4)
    if tx >= 0.3:
        sc = 0.42 * min(1.0, tx / 0.6)
        add("chat", sc, f"column '{text_c['name']}': free text in {pct(tag(text_c, 'prose') + tag(text_c, 'word'))} "
                        f"of values (average {(text_c.get('len') or {}).get('avg', 0):.0f} characters"
                        f"{script_note(text_c)})")
        if ts_ok:
            add("chat", 0.18, why_ts)
        if sender_c is not None:
            j = jmap.get(sender_c["name"])
            add("chat", 0.15, f"column '{sender_c['name']}' identifies the sender" +
                (f" (joins {j['ref_table']}.{j['ref_key']}, {pct(j['overlap'])} of values found)" if j else ""))
        if conv_c is not None:
            j = jmap.get(conv_c["name"])
            add("chat", 0.1, f"column '{conv_c['name']}' groups messages into conversations" +
                (f" (joins {j['ref_table']}.{j['ref_key']})" if j else ""))
        if recip_c is not None:
            add("chat", 0.05, f"column '{recip_c['name']}' identifies the recipient")
        if dir_chat:
            add("chat", 0.08, dir_chat["why"])
        if table_hint(t, "chat"):
            add("chat", 0.12, f"table name '{t}' suggests messages")
        if sender_c is None and conv_c is None and recip_c is None:
            add("chat", -0.15, "no sender / conversation column found")
        if not ts_ok:
            add("chat", -0.1, "no time column found")
    # ---------------- other: dated free text without people (notes, diary entries, posts)
    if tx >= 0.5 and sender_c is None and conv_c is None and recip_c is None:
        add("other", 0.33 * min(1.0, tx / 0.6), f"column '{text_c['name']}': free text in "
                                                  f"{pct(tag(text_c, 'prose') + tag(text_c, 'word'))} of values "
                                                  f"(no sender / conversation column: notes or posts)")
        if ts_ok:
            add("other", 0.15, why_ts)
        ttl = [c for c in cols if c is not text_c and hint(c["name"], "title") and frac(c, "prose", "word") > 0.3]
        if ttl:
            add("other", 0.07, f"title column '{ttl[0]['name']}'")
        if table_hint(t, "other"):
            add("other", 0.15, f"table name '{t}' suggests notes / posts")
    # ---------------- call
    num_c = best(lambda c: max(number_score(c), frac(c, "jid", "handle") * 0.8), min_s=0.5, hint_role="number")
    dur_c = best(duration_score, min_s=0.5)
    dir_call = next((d for d in (direction_of(c, "call") for c in cols) if d), None)
    who_call = num_c or sender_c or (next((c for c in cols if jmap.get(c["name"], {}).get("display")
                                           and has_word(jmap[c["name"]]["ref_table"], PEOPLE_TABLE)), None))
    if dur_c is not None or table_hint(t, "call"):
        if dur_c is not None:
            add("call", 0.3, f"column '{dur_c['name']}': call duration (name and non-negative numbers)")
        if who_call is not None:
            add("call", 0.25, f"column '{who_call['name']}': the other party "
                              f"({pct(number_score(who_call))} phone numbers)" if who_call is num_c else
                f"column '{who_call['name']}': the other party")
        if ts_ok:
            add("call", 0.18, why_ts)
        if dir_call:
            add("call", 0.08, dir_call["why"])
        if table_hint(t, "call"):
            add("call", 0.18, f"table name '{t}' suggests calls")
        if tx >= 0.5 and not hint(text_c["name"], "text"):
            add("call", -0.1, f"free text in '{text_c['name']}' (unusual for a call log)")
        elif tx >= 0.5:
            add("call", -0.2, f"message text in '{text_c['name']}' (unusual for a call log)")
    # ---------------- contact
    nm_c = best(name_score, min_s=0.5, hint_role="name")
    id_c = best(ident_score, exclude={nm_c["name"]} if nm_c else (), min_s=0.5)
    email_c = best(lambda c: frac(c, "email"), min_s=0.5)
    if nm_c is not None and (id_c is not None or table_hint(t, "contact")):
        add("contact", 0.3, f"column '{nm_c['name']}': person names in {pct(tag(nm_c, 'name'))} of values")
        if id_c is not None:
            add("contact", 0.3, f"column '{id_c['name']}': identifiers (phone / e-mail / handle) in "
                                f"{pct(ident_score(id_c))} of values")
        if table_hint(t, "contact"):
            add("contact", 0.17, f"table name '{t}' suggests contacts / users")
        if nm_c["distinct_ratio"] >= 0.8:
            add("contact", 0.08, f"'{nm_c['name']}' values are mostly distinct")
        if tx >= 0.5 and text_c is not nm_c:
            add("contact", -0.25, f"free text in '{text_c['name']}' (unusual for contacts)")
        if dur_c is not None:
            add("contact", -0.2, f"duration column '{dur_c['name']}' (looks like calls)")
        refd = sum(1 for tt, jj in joins.items() for j in jj if j["ref_table"] == t)
        if refd:
            add("contact", 0.07, f"referenced by {refd} column(s) of other tables")
    # ---------------- location
    la, lo, scale, why_c = coord_cols(cols)
    if la is not None:
        add("location", 0.55, f"columns '{la['name']}' / '{lo['name']}': latitude / longitude ({why_c})")
        if ts_ok:
            add("location", 0.2, why_ts)
        if table_hint(t, "location"):
            add("location", 0.12, f"table name '{t}' suggests locations")
        acc = [c["name"] for c in cols if hint(c["name"], "accuracy")]
        if acc:
            add("location", 0.05, f"accuracy / speed / altitude column(s): {', '.join(acc[:3])}")
    # ---------------- web
    url_c = best(lambda c: frac(c, "url"), min_s=0.6, hint_role="url")
    if url_c is not None:
        add("web", 0.4, f"column '{url_c['name']}': web addresses in {pct(tag(url_c, 'url'))} of values")
        title_c = best(lambda c: frac(c, "prose", "word", "name") if hint(c["name"], "title") else 0, min_s=0.3)
        if title_c is not None:
            add("web", 0.15, f"column '{title_c['name']}': page titles")
        if ts_ok:
            add("web", 0.18, why_ts)
        if table_hint(t, "web"):
            add("web", 0.15, f"table name '{t}' suggests browsing history")
        vis = [c["name"] for c in cols if hint(c["name"], "visits")]
        if vis:
            add("web", 0.07, f"visit counter column '{vis[0]}'")
        if tag(url_c, "resource_url") > 0.5:
            add("web", -0.3, f"most addresses in '{url_c['name']}' are app resources / API endpoints, not pages")
        if any("blob" in c["tags"] or "json" in c["tags"] for c in cols if c["types"]["blob"]):
            add("web", -0.12, "binary / JSON payload column (looks like a network cache)")
        if tx >= 0.5:
            add("web", -0.15, f"free text in '{text_c['name']}'")
    # ---------------- transaction
    amt_c = best(amount_score, min_s=0.5)
    if amt_c is not None:
        add("transaction", 0.35, f"column '{amt_c['name']}': money amounts")
        if ts_ok:
            add("transaction", 0.15, why_ts)
        cp = colrole("counterparty", exclude={amt_c["name"]}) or best(
            lambda c: max(frac(c, "upi"), number_score(c) * 0.8, name_score(c) * 0.8)
            if hint(c["name"], "counterparty") else 0, exclude={amt_c["name"]}, min_s=0.4)
        if cp is not None:
            add("transaction", 0.15, f"column '{cp['name']}': counterparty")
        if not ts_ok:
            add("transaction", -0.2, "no time column found")
        if table_hint(t, "transaction"):
            add("transaction", 0.22, f"table name '{t}' suggests payments / loans / transactions")
        st = [c["name"] for c in cols if tokens(c["name"]) & {"status", "txnstatus", "state", "type", "txntype",
                                                                "mode", "drcr"} and c.get("values")]
        if st:
            add("transaction", 0.05, f"status / type column '{st[0]}'")
        if tx >= 0.5 and not hint(text_c["name"], "text"):
            add("transaction", -0.1, f"free text in '{text_c['name']}'")
    if neg:
        for k in KINDS:
            if score[k] > 0:
                add(k, -0.3, f"table name '{t}' suggests a cache / settings / analytics table")
    kind = max(KINDS, key=lambda k: (round(score[k], 4), -KINDS.index(k)))
    conf = round(max(0.0, min(0.97, score[kind])), 3)
    if conf < THRESHOLD:
        return {"table": t, "kind": None, "scores": {k: round(v, 3) for k, v in score.items()},
                "reasons": reasons[kind]}
    # ---------------- mapping
    fields: dict = {}
    if ts_ok:
        fields["ts"] = {"column": ts_c["name"], "format": ts_c["ts"]["format"], "tz": "UTC"}
        if ts_c["ts"].get("pattern"):
            fields["ts"]["pattern"] = ts_c["ts"]["pattern"]
    used_joins: list = []

    def use(c):
        if c is None:
            return None
        j = jmap.get(c["name"])
        if j is not None and j not in used_joins:
            used_joins.append(j)
        return c["name"]
    notes = []
    if kind == "chat":
        fields["text"] = text_c["name"]
        if sender_c is not None:
            fields["sender"] = use(sender_c)
        if recip_c is not None:
            fields["recipient"] = use(recip_c)
        if conv_c is not None:
            fields["conversation"] = use(conv_c)
        if media_c is not None and media_c is not text_c:
            fields["media"] = media_c["name"]
        d = dir_chat
        if d is None and sender_c is not None and 0.05 <= sender_c["null_pct"] <= 0.95:
            d = {"column": sender_c["name"], "outgoing": [None], "certain": False,
                 "why": f"'{sender_c['name']}' is empty in {pct(sender_c['null_pct'])} of rows: empty sender ASSUMED "
                        f"to be the device owner (outgoing) - check"}
        if d is None and sender_c is not None and sender_c["name"] in jmap:
            j = jmap[sender_c["name"]]
            si = self_ids(con, profs[j["ref_table"]], j["ref_key"])
            if si:
                d = {"column": sender_c["name"], "outgoing": si[0], "certain": True,
                     "why": f"{j['ref_table']}.{si[1]} marks the device owner's account (id {', '.join(map(str, si[0]))})"}
        if d is not None:
            fields["direction"] = {k: v for k, v in d.items() if k in ("column", "outgoing")}
            if d is not dir_chat:
                reasons[kind].append(d["why"])
            if not d.get("certain"):
                notes.append("direction rule is an assumption")
        else:
            notes.append("no direction found: every message is shown as incoming")
        # conversation chain: thread table that itself points at a person
        if conv_c is not None and conv_c["name"] in jmap:
            j = jmap[conv_c["name"]]
            for j2 in joins.get(j["ref_table"], []):
                if j2["display"] and has_word(j2["ref_table"], PEOPLE_TABLE):
                    used_joins.append({**j2, "from": used_joins.index(j)})
                    reasons[kind].append(f"conversation '{j['ref_table']}' names its peer through "
                                         f"{j['ref_table']}.{j2['column']} -> {j2['ref_table']}")
                    break
    elif kind == "call":
        if num_c is not None:
            fields["number"] = use(num_c)
        elif who_call is not None:
            fields["number"] = use(who_call)
        nmc = best(name_score, exclude={fields.get("number")}, min_s=0.5, hint_role="name")
        if nmc is not None:
            fields["name"] = nmc["name"]
        if dur_c is not None:
            fields["duration"] = dur_c["name"]
        if dir_call:
            fields["direction"] = {k: v for k, v in dir_call.items() if k in ("column", "outgoing", "missed")}
            if not dir_call.get("certain"):
                notes.append("direction rule is an assumption")
    elif kind == "contact":
        fields["name"] = nm_c["name"]
        if id_c is not None:
            fields["number"] = id_c["name"]
        if email_c is not None and email_c is not id_c:
            fields["email"] = email_c["name"]
    elif kind == "location":
        fields["lat"], fields["lon"] = la["name"], lo["name"]
        if scale != 1.0:
            fields["coord_scale"] = scale
    elif kind == "web":
        fields["url"] = url_c["name"]
        tc = best(lambda c: frac(c, "prose", "word", "name") if hint(c["name"], "title") else 0, min_s=0.3)
        if tc is not None:
            fields["title"] = tc["name"]
    elif kind == "transaction":
        fields["amount"] = amt_c["name"]
        cp = colrole("counterparty", exclude={amt_c["name"]}) or best(
            lambda c: max(frac(c, "upi"), number_score(c) * 0.8, name_score(c) * 0.8)
            if hint(c["name"], "counterparty") else 0, exclude={amt_c["name"]}, min_s=0.4)
        if cp is not None:
            fields["counterparty"] = use(cp)
        dtx = next((d for d in (direction_of(c, "transaction") for c in cols) if d), None)
        if dtx:
            fields["direction"] = {"column": dtx["column"], "outgoing": dtx["outgoing"]}
            reasons[kind].append(dtx["why"].replace("outgoing", "money out (debit)"))
        if tx >= 0.3 and text_c is not cp:
            fields["text"] = text_c["name"]
    elif kind == "other":
        fields["text"] = text_c["name"]
        ttl = [c for c in cols if c is not text_c and hint(c["name"], "title") and frac(c, "prose", "word") > 0.3]
        if ttl:
            fields["title"] = ttl[0]["name"]
    mapping = {"table": t, "joins": [_join_out(j) for j in used_joins], "fields": fields}
    if prof.get("rowid") is False:
        notes.append("table has no rowid: rows are addressed by position")
    return {"table": t, "kind": kind, "confidence": conf, "mapping": mapping, "reasons": reasons[kind],
            "notes": notes, "scores": {k: round(v, 3) for k, v in score.items()}}


def _join_out(j: dict) -> dict:
    o = {"column": j["column"], "ref_table": j["ref_table"], "ref_key": j["ref_key"], "display": list(j["display"])}
    if j.get("from") is not None:
        o["from"] = j["from"]
    return o


def fmt_label(f: str) -> str:
    return {"unix_s": "Unix seconds", "unix_ms": "Unix milliseconds", "unix_us": "Unix microseconds",
            "unix_ns": "Unix nanoseconds", "cocoa_s": "Apple Cocoa seconds", "cocoa_ns": "Apple Cocoa nanoseconds",
            "webkit_us": "WebKit/Chrome microseconds (1601)", "filetime": "Windows FILETIME", "iso": "ISO-8601 text",
            "rfc2822": "RFC 2822 text", "dmy": "dd/mm/yyyy text", "ymd_slash": "yyyy/mm/dd text"}.get(f, f)


def pct(x: float) -> str:
    return f"{round(100 * max(0.0, min(1.0, x)))}%"


def script_note(c: dict) -> str:
    sc = c.get("scripts") or {}
    named = {"devanagari": "Devanagari", "indic": "other Indic script", "cjk": "CJK", "arabic": "Arabic",
             "cyrillic": "Cyrillic"}
    parts = [f"{named[k]} {pct(v)}" for k, v in sc.items() if k in named and v >= 0.05]
    return ("; " + ", ".join(parts)) if parts else ""


# ------------------------------------------------------------------ database
def detect_db(path: str, vpath: str = "", budget: float = TIME_BUDGET) -> dict:
    """Profile + classify every user table of a SQLite file (opened read-only, immutable; never modified).

    Returns {"tables": n, "profiled": n, "skipped": [{table, reason}], "candidates": [...], "seconds", "truncated"}.
    """
    from .appguess import guess_app
    t0 = time.monotonic()
    deadline = t0 + budget
    con = P.open_db(path)
    res = {"tables": 0, "profiled": 0, "skipped": [], "candidates": [], "truncated": False}
    try:
        tables = P.list_tables(con)
        res["tables"] = len(tables)
        profs: dict = {}
        for tb in tables:
            if tb["skip"]:
                res["skipped"].append({"table": tb["name"], "reason": tb["skip"]})
                continue
            if time.monotonic() > deadline:
                res["truncated"] = True
                res["skipped"].append({"table": tb["name"], "reason": "time budget exhausted"})
                continue
            try:
                pr = P.profile_table(con, tb["name"], deadline)
            except sqlite3.Error as e:
                res["skipped"].append({"table": tb["name"], "reason": f"unreadable: {e}"})
                continue
            if pr["row_count"] < P.MIN_ROWS:
                res["skipped"].append({"table": tb["name"], "reason": f"only {pr['row_count']} row(s)"})
                profs[tb["name"]] = pr          # still usable as a join target
                pr["tiny"] = True
                continue
            profs[tb["name"]] = pr
        res["profiled"] = sum(1 for p in profs.values() if not p.get("tiny"))
        joins = find_joins(con, profs, deadline + 2.0)
        for jl in joins.values():
            for j in jl:
                j["display"] = display_cols(profs[j["ref_table"]])
        app = guess_app(vpath)
        from .decode import decode_rows
        for tname in sorted(profs):
            pr = profs[tname]
            if pr.get("tiny"):
                continue
            c = classify_table(con, pr, profs, joins)
            if not c or not c.get("kind"):
                continue
            c["row_count"] = pr["row_count"]
            c["app_guess"] = app["app"] if app else None
            if app:
                c["reasons"] = c["reasons"] + [app["why"]]
            c["profile"] = public_profile(pr)
            c["joins_found"] = [{k: v for k, v in j.items() if k != "display"} | {"display": j.get("display", [])}
                                for j in joins.get(tname, [])]
            try:
                c["sample"] = decode_rows(con, c["mapping"], c["kind"], limit=10)
            except Exception as e:  # noqa: BLE001 - a sample failure must not lose the candidate
                c["sample"] = []
                c["notes"].append(f"sample decode failed: {type(e).__name__}: {e}")
            res["candidates"].append(c)
    finally:
        con.close()
    res["seconds"] = round(time.monotonic() - t0, 3)
    return res


def public_profile(pr: dict) -> dict:
    return {"table": pr["table"], "row_count": pr["row_count"], "sampled": pr.get("sampled", 0),
            "rowid": pr.get("rowid"), "columns": pr["columns"],
            "sample_method": f"first {P.HEAD} + last {P.TAIL} + {P.PROBES}x{P.PROBE_ROWS} rows at evenly spaced rowids"}
