"""Chat conversations and e-mail threads (docs/FEATURES_B1.md §5). Read-only views over parsed data.

Conversations are the ``chat.message`` artifacts grouped by source item + chat name.

  GET /api/cases/{c}/conversations?q=&custodian=&platform=&sort=last|messages|name&page=&page_size=
      -> {total, items: Conversation[]}
      Conversation = {key, chat, display_name, source_item_id, source_name, vpath, platform, app, custodian,
                      participants, message_count, first_ts, last_ts, owner, owner_basis}
      key = "<item_id>:<chat>" percent-encoded (safe to put in a URL path as-is; an extra encodeURIComponent()
      by the client is tolerated). q = case-insensitive substring of chat / participants / source name, or a
      message matching q (search query language, fts over the message artifacts).
  GET /api/cases/{c}/conversations/{key}/messages?around=&before=&after=&q=&page=&page_size=
      -> {key, chat, display_name, platform, app, source_item_id, source_name, custodian, owner, owner_basis,
          total, offset, has_more_before, has_more_after, hits?, query_error?, items: Message[]}
      Message = {artifact_id, seq, ts, sender, text, direction: 'in'|'out'|'system', attachments?, hit?,
                 forwarded_from?, locator}
      Order: time order (a message without a time keeps its place after the previous message in the source).
      Windows: ``around=<artifact_id>`` page_size messages centred on it; ``before=<artifact_id>`` the page_size
      messages immediately before it; ``after=<artifact_id>`` the page_size messages immediately after it;
      otherwise ``page``. With ``q`` alone the list is FILTERED to matching messages (total = matches); with an
      anchor (around/before/after) the context is unfiltered and matches carry ``hit: true``. q uses the search
      query language over the message text and attachment names; ``name:`` scopes to the sender.
  Artifact tags (analyser/features/artifact_tags.py): ``tag=any|<tag ids>`` on the list keeps conversations with
  tagged messages, on messages filters like ``q`` (combined with it); conversations carry ``tagged`` (count) and
  messages ``tags: [{id, name, color, note}]`` when tagged.
  GET /api/cases/{c}/artifacts/{artifact_id}/conversation -> {key, chat, source_item_id, seq} (for "open in chat")

Direction (derived; conservative - anything not proven to be the device owner is 'in'):
  'system'  sender missing/"(system)", Telegram service actions, WhatsApp notices (encryption, security code,
            group created/joined/left ... attributed to the group itself)
  'out'     the record itself says so (phone databases: is_from_me / type=2 -> data.direction, sender
            "(device owner)"), or the sender is the conversation owner determined by, in order:
              export_owner       Telegram export "personal_information" names the account owner
              custodian          sender equals the evidence custodian's name, directly or through identity resolution
                                 (analyser/api/identity.py: e-mail display names, contact cards)
              one_to_one_export  WhatsApp "WhatsApp Chat with X" / Telegram personal_chat export with exactly two
                                 senders, one of them X: the other is the account that made the export
  'in'      everything else
The rule used is returned as ``owner_basis`` so the examiner can see why a message is shown as outgoing.

E-mail threads (emails.thread_id assigned at ingest finalise):
  GET /api/cases/{c}/threads/{thread_id}   GET /api/cases/{c}/items/{id}/thread  (404 if none)
      -> {thread_id, subject, participants, message_count, item_count, items: ThreadItem[]}
      ThreadItem = {item_id, name, message_id, sent_at, from, from_name, to, cc, subject, snippet, attachment_count,
                    is_inclusive, in_reply_to_item, reply_basis, parent_missing, depth, is_duplicate, dup_of,
                    custodian}
  Reply tree from In-Reply-To, else the nearest earlier References id present in the case. Copies of one message
  (same Message-ID, e.g. sender's and recipient's mailbox) share their position; replies point at the first
  non-duplicate copy. ``parent_missing`` = the message it replies to is not in the case (nearest available
  ancestor used). ``is_inclusive`` = no message in the thread replies to it (leaf of the reply tree).
  ``snippet`` = start of the body with the extractor's header block, quoted '>' lines and quoted/forwarded
  history removed.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
from collections import OrderedDict
from urllib.parse import quote, unquote

from fastapi import APIRouter, HTTPException, Request

from analyser.api.identity import identities, key_of, norm_name
from analyser.api.search import QueryError, fts_expression, parse_query
from analyser.api.state import state_of
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.ingest.finalise import _SUBJ_PREFIX, _ids

router = APIRouter()

CHAT_EXPR = "COALESCE(CAST(json_extract(a.data, '$.chat') AS TEXT), '')"
SYSTEM_SENDERS = {"(system)", "system", ""}
DEVICE_OWNER = "(device owner)"
MAX_PAGE_SIZE = 1000

# ------------------------------------------------------------------ helpers


def platform_of(app: str | None) -> str:
    a = (app or "").lower()
    if "whatsapp" in a:
        return "whatsapp"
    if "telegram" in a:
        return "telegram"
    if "sms" in a or "imessage" in a or "mms" in a or a == "rcs":
        return "sms"
    return "other"


_WA_EXPORT = re.compile(r"(?i)^whatsapp chat (?:with|-|mit|avec|con)\s*(.+)$")


def _stem(name: str | None) -> str:
    return os.path.splitext(os.path.basename((name or "").replace("\\", "/")))[0]


def display_name(chat: str, source_name: str | None, parent_name: str | None) -> str:
    """Human name of a chat. iOS WhatsApp exports are always called '_chat.txt': use the enclosing
    'WhatsApp Chat - <name>' folder/zip instead (the stored chat value is left untouched)."""
    if chat == "_chat" and parent_name:
        m = _WA_EXPORT.match(_stem(parent_name))
        if m:
            return m.group(1).strip()
        return _stem(parent_name)
    return chat


def make_key(item_id: int, chat: str) -> str:
    return quote(f"{item_id}:{chat}", safe="")


def parse_key(key: str) -> tuple[int, str]:
    k = key
    if ":" not in k and "%3a" in k.lower():
        k = unquote(k)
    iid, sep, chat = k.partition(":")
    if not sep:
        raise HTTPException(404, f"Conversation not found: {key}")
    try:
        return int(iid), chat
    except ValueError:
        raise HTTPException(404, f"Conversation not found: {key}")


def _version(db_file: str) -> tuple:
    out = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(db_file + suffix)
            out += [st.st_mtime_ns, st.st_size]
        except OSError:
            out += [0, 0]
    return tuple(out)


def _db_file(con) -> str:
    try:
        return con.execute("PRAGMA database_list").fetchone()[2] or ""
    except sqlite3.Error:
        return ""


# ------------------------------------------------------------- system messages
# Notices WhatsApp writes into the chat itself (never typed by a user); matched on the whole message start.
_SYS_ANY = [re.compile(p, re.I) for p in (
    r"^messages (and calls )?(to this (group|chat) )?are (now )?(secured with )?end-to-end encrypt",
    r"^messages and calls are end-to-end encrypted",
    r"^your security code with .{1,100} changed",
    r"^this (chat|business) (is with|uses) .{0,80}(business|meta)",
    r"^you (blocked|unblocked) this (contact|business)",
    r"^disappearing messages (were|are|have been) ",
    r"^.{1,100} turned (on|off) disappearing messages",
)]
# Group events; on iOS exports they are attributed to the group itself (sender == group name).
_SYS_GROUP = [re.compile(p, re.I) for p in (
    r"^.{0,100}\bcreated (the )?group\b", r"^.{0,100}\bcreated this group\b", r"^.{0,100}\badded\b",
    r"^.{0,100}\bremoved\b", r"^.{0,100}\bleft$", r"^.{0,100}\bjoined using this group'?s invite link",
    r"^.{0,100}\bchanged (the|this) (subject|group)", r"^.{0,100}\bchanged this group'?s",
    r"^.{0,100}\bchanged the group (description|icon|settings)", r"^.{0,100}\bdeleted this group'?s icon",
    r"^.{0,100}\bis now an admin", r"^.{0,100}\bno longer an admin", r"^.{0,100}\bchanged (their|his|her) phone number",
    r"^.{0,100}\bchanged to \+?\d",
)]
# A WhatsApp Android event containing ': ' that the export parser split into a pseudo-sender.
_SYS_PSEUDO_SENDER = re.compile(r"\b(changed the subject|changed this group|changed the group|created group)\b", re.I)
_TG_ACTION = re.compile(r"^[a-z]+(?:_[a-z]+)+$")


def is_system(d: dict, c: dict) -> bool:
    """True for notices generated by the app rather than written by a participant (see module docstring)."""
    sender = str(d.get("sender") or "").strip()
    if sender in SYSTEM_SENDERS:
        return True
    text = str(d.get("text") or "").replace("\u200e", "").strip()
    platform = c["platform"]
    if platform == "telegram" and _TG_ACTION.match(text) and not d.get("file") and not d.get("photo"):
        return True   # Telegram service message: the parser stores the action name as text
    if platform == "whatsapp":
        if sender in c["_pseudo"]:
            return True   # iOS export: group notices are attributed to the group itself
        if any(rx.match(text) for rx in _SYS_ANY):
            return True
        if _SYS_PSEUDO_SENDER.search(sender):
            return True
        if c["_is_group"] and c["_display_norm"] and norm_name(sender) == c["_display_norm"] \
                and any(rx.match(text) for rx in _SYS_GROUP):
            return True
    return False


# ----------------------------------------------------------- conversation index
_cache_lock = threading.Lock()
_index_cache: dict[str, tuple[tuple, dict]] = {}


def conversation_index(con) -> dict:
    """{(item_id, chat): conv} for the whole case, cached per database version."""
    db_file = _db_file(con)
    ver = _version(db_file) if db_file else None
    with _cache_lock:
        hit = _index_cache.get(db_file)
        if hit and ver is not None and hit[0] == ver:
            return hit[1]
    idx = _build_index(con)
    if db_file:
        with _cache_lock:
            _index_cache[db_file] = (ver, idx)
    return idx


def _build_index(con) -> dict:
    convs: dict[tuple[int, str], dict] = {}
    for iid, chat, sender, n, first, last, app, ctype in con.execute(
            f"SELECT a.item_id, {CHAT_EXPR}, CAST(json_extract(a.data, '$.sender') AS TEXT), COUNT(*), MIN(a.ts), "
            f"MAX(a.ts), MAX(json_extract(a.data, '$.app')), MAX(json_extract(a.data, '$.chat_type')) "
            f"FROM artifacts a WHERE a.type = 'chat.message' GROUP BY 1, 2, 3"):
        c = convs.get((iid, chat))
        if c is None:
            c = convs[(iid, chat)] = {"item_id": iid, "chat": chat, "senders": {}, "message_count": 0, "first": None,
                                      "last": None, "app": None, "chat_type": None}
        c["message_count"] += n
        if sender is not None:
            c["senders"][sender] = c["senders"].get(sender, 0) + n
        if first is not None and (c["first"] is None or first < c["first"]):
            c["first"] = first
        if last is not None and (c["last"] is None or last > c["last"]):
            c["last"] = last
        c["app"] = c["app"] or app
        c["chat_type"] = c["chat_type"] or ctype
    if not convs:
        return {}
    items: dict[int, tuple] = {}
    ids = sorted({k[0] for k in convs})
    for part in chunks(ids):
        for r in con.execute(f"SELECT i.id, i.name, i.vpath, i.custodian_id, i.meta, p.name FROM items i "
                             f"LEFT JOIN items p ON p.id = i.parent_id WHERE i.id IN ({qmarks(len(part))})", part):
            items[r[0]] = tuple(r)
    cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    idt = identities(con)
    out = {}
    for key, c in convs.items():
        it = items.get(key[0])
        if it is None:
            continue
        _, name, vpath, cid, meta, parent_name = it
        meta = jloads(meta, {}) or {}
        platform = platform_of(c["app"] or meta.get("app") or meta.get("parser"))
        disp = display_name(c["chat"], name, parent_name)
        participants = sorted((s for s in c["senders"] if s.strip() not in SYSTEM_SENDERS),
                              key=lambda s: (-c["senders"][s], s.lower()))
        dn = norm_name(disp)
        pseudo: set[str] = set()
        if platform == "whatsapp" and dn:
            # iOS exports attribute group notices to the group itself: a "sender" named like the group, next to
            # at least two real participants, is not a participant
            named = [s for s in participants if norm_name(s) == dn]
            others = [s for s in participants if norm_name(s) != dn]
            if named and len(others) >= 2:
                pseudo, participants = set(named), others
        c.update(source_name=name, vpath=vpath, custodian=cust.get(cid), platform=platform, display_name=disp,
                 participants=participants, export_owner=meta.get("owner"), parent_name=parent_name,
                 _pseudo=pseudo, _display_norm=dn)
        c["_is_group"] = _is_group(c)
        owners, owner, basis = _owner(c, idt)
        c.update(owner_senders=owners, owner=owner, owner_basis=basis)
        out[key] = c
    return out


def _owner(c: dict, idt) -> tuple[set, str | None, str | None]:
    """Senders in this conversation that are the device owner / exporting account, the display value and the rule
    that proved it. Conservative: no rule -> nobody (all messages 'in')."""
    senders = [s for s in c["participants"]]
    if DEVICE_OWNER in c["senders"]:
        return {DEVICE_OWNER}, DEVICE_OWNER, "device_record"
    eo = c.get("export_owner")
    if eo:
        m = {s for s in senders if s == eo or norm_name(s) == norm_name(eo)}
        if m:
            return m, _top(m, c), "export_owner"
    cust = c.get("custodian")
    if cust:
        cn = norm_name(cust)
        ck = key_of(cust)
        known = cust in idt.canon or cust in idt.members or bool(ck and ck in idt.parent)
        ccanon = idt.resolve(cust) if known else None
        m = set()
        for s in senders:
            if cn and norm_name(s) == cn:
                m.add(s)
            elif ccanon is not None and idt.resolve(s) == ccanon:
                m.add(s)   # linked to the custodian's name by identity evidence (e-mail display name, contact card)
        if m:
            return m, _top(m, c), "custodian"
    if c["platform"] in ("whatsapp", "telegram") and len(senders) == 2:
        one_to_one = False
        if c["platform"] == "telegram":
            one_to_one = (c.get("chat_type") or "personal_chat") == "personal_chat"
        else:
            src = _stem(c.get("source_name"))
            one_to_one = bool(_WA_EXPORT.match(src)) or (src == "_chat" and bool(_WA_EXPORT.match(_stem(c.get("parent_name")))))
        if one_to_one:
            dn = norm_name(c["display_name"])
            named = [s for s in senders if norm_name(s) == dn]
            if dn and len(named) == 1:
                other = next(s for s in senders if s != named[0])
                return {other}, other, "one_to_one_export"
    return set(), None, None


def _top(m: set, c: dict) -> str:
    return sorted(m, key=lambda s: (-c["senders"].get(s, 0), s))[0]


def _is_group(c: dict) -> bool:
    ct = (c.get("chat_type") or "").lower()
    if ct:
        return ct != "personal_chat" and ct not in ("saved_messages", "bot_chat")
    return bool(c.get("_pseudo")) or len(c["participants"]) > 2


def _public(c: dict) -> dict:
    return {"key": make_key(c["item_id"], c["chat"]), "chat": c["chat"], "display_name": c["display_name"],
            "source_item_id": c["item_id"], "source_name": c["source_name"], "vpath": c["vpath"],
            "platform": c["platform"], "app": c["app"], "custodian": c["custodian"],
            "participants": c["participants"], "message_count": c["message_count"], "first_ts": iso(c["first"]),
            "last_ts": iso(c["last"]), "owner": c["owner"], "owner_basis": c["owner_basis"]}


def direction(d: dict, c: dict) -> str:
    rec = d.get("direction")
    if rec in ("in", "out"):
        return rec   # recorded by the source database (is_from_me / message type)
    if is_system(d, c):
        return "system"
    sender = d.get("sender")
    if sender == DEVICE_OWNER or (sender is not None and sender in c["owner_senders"]):
        return "out"
    return "in"


def attachments_of(d: dict) -> list[str]:
    out = []
    for k in ("attachment", "file", "photo"):
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
        elif isinstance(v, list):
            out += [str(x) for x in v if x]
    return out


# ------------------------------------------------------------------ list
@router.get("/cases/{c}/conversations")
def list_conversations(c: str, request: Request, q: str | None = None, custodian: str | None = None,
                       platform: str | None = None, sort: str = "last", page: int = 1, page_size: int = 100,
                       tag: str | None = None):
    page = max(1, page or 1)
    page_size = min(MAX_PAGE_SIZE, max(1, page_size or 100))
    custs = {x.strip() for x in (custodian or "").split(",") if x.strip()}
    plats = {x.strip().lower() for x in (platform or "").split(",") if x.strip()}
    res: dict = {"total": 0, "items": []}
    with state_of(request).ro(c) as case:
        con = case.db
        convs = list(conversation_index(con).values())
        if custs:
            convs = [x for x in convs if x["custodian"] in custs]
        if plats:
            convs = [x for x in convs if x["platform"] in plats]
        if q and q.strip():
            ql = q.strip().lower()
            meta_hit = {(x["item_id"], x["chat"]) for x in convs
                        if ql in x["chat"].lower() or ql in x["display_name"].lower()
                        or ql in (x["source_name"] or "").lower() or any(ql in p.lower() for p in x["participants"])}
            msg_hit: set = set()
            try:
                expr = fts_expression(q)
            except QueryError as e:
                expr = ""
                res["query_error"] = str(e)
            if expr:
                try:
                    msg_hit = {(r[0], r[1]) for r in con.execute(
                        f"SELECT DISTINCT a.item_id, {CHAT_EXPR} FROM artifacts a WHERE a.type = 'chat.message' "
                        f"AND a.id IN (SELECT rowid FROM fts_artifacts WHERE fts_artifacts MATCH ?)", (expr,))}
                except sqlite3.OperationalError as e:
                    res["query_error"] = f"Invalid query: {str(e).replace('fts5: ', '')}"
            convs = [x for x in convs if (x["item_id"], x["chat"]) in meta_hit | msg_hit]
        tagged = _tagged_counts(con, tag)   # artifact tags (features/artifact_tags.py): {(item_id, chat): n}
        if tag and tag.strip():
            convs = [x for x in convs if tagged.get((x["item_id"], x["chat"]))]
    if sort == "messages":
        convs.sort(key=lambda x: (-x["message_count"], x["display_name"].lower(), x["item_id"]))
    elif sort == "name":
        convs.sort(key=lambda x: (x["display_name"].lower(), x["item_id"], x["chat"]))
    else:
        convs.sort(key=lambda x: (x["last"] is None, -(x["last"] or 0), x["item_id"], x["chat"]))
    res["total"] = len(convs)
    res["items"] = []
    for x in convs[(page - 1) * page_size: page * page_size]:
        pub = _public(x)
        if tagged.get((x["item_id"], x["chat"])):
            pub["tagged"] = tagged[(x["item_id"], x["chat"])]
        res["items"].append(pub)
    return res


def _tagged_counts(con, tag: str | None = None) -> dict:
    """{(item_id, chat): number of tagged messages} (only tags in ``tag`` when given; see artifact_tags.tag_filter)."""
    from analyser.features.artifact_tags import any_tagged, tagged_subquery
    if not any_tagged(con):
        return {}
    sub, tp = tagged_subquery(tag)
    return {(r[0], r[1]): r[2] for r in con.execute(
        f"SELECT a.item_id, {CHAT_EXPR}, COUNT(*) FROM ({sub}) t CROSS JOIN artifacts a ON a.id = t.artifact_id "
        f"WHERE a.type = 'chat.message' GROUP BY 1, 2", tp)}


# -------------------------------------------------------------- messages
_hits_lock = threading.Lock()
_hits_cache: OrderedDict = OrderedDict()
_SCOPED = re.compile(r"\b(name|content|meta)\s*:")


def _order(rows: list[tuple]) -> list[int]:
    """rows (id, ts) in source order -> ids in time order; a message without a time keeps its source position
    (it inherits the previous message's time for sorting)."""
    eff, last = [], None
    for aid, ts in rows:
        if ts is not None:
            last = ts
        eff.append((last if last is not None else float("-inf"), aid))
    eff.sort()
    return [aid for _, aid in eff]


def message_hits(con, conv_rows: list[int], q: str) -> set[int] | None:
    """Artifact ids (of this conversation) whose text / attachment names (``name:`` = sender) match q in the
    search query language. None when q has no searchable part. Raises QueryError."""
    pq = parse_query(q)
    if not pq.fts and not pq.negative:
        return None
    db_file = _db_file(con)
    ck = (db_file, _version(db_file) if db_file else None, tuple(conv_rows[:1]), len(conv_rows), q)
    with _hits_lock:
        if ck in _hits_cache:
            _hits_cache.move_to_end(ck)
            return _hits_cache[ck]
    mem = sqlite3.connect(":memory:")
    try:
        mem.execute("CREATE VIRTUAL TABLE m USING fts5(name, content, meta, tokenize = 'unicode61 remove_diacritics 2')")
        for part in chunks(conv_rows):
            rows = []
            for aid, data in con.execute(f"SELECT id, data FROM artifacts WHERE id IN ({qmarks(len(part))})", part):
                d = jloads(data, {}) or {}
                rows.append((aid, str(d.get("sender") or ""), str(d.get("text") or ""), " ".join(attachments_of(d))))
            mem.executemany("INSERT INTO m(rowid, name, content, meta) VALUES (?,?,?,?)", rows)

        def run(expr: str) -> set[int]:
            bare = re.sub(r'"(?:[^"]|"")*"', "", expr)
            scoped = expr if _SCOPED.search(bare) else "{content meta} : (" + expr + ")"
            try:
                return {r[0] for r in mem.execute("SELECT rowid FROM m WHERE m MATCH ?", (scoped,))}
            except sqlite3.OperationalError as e:
                raise QueryError(f"Invalid query: {str(e).replace('fts5: ', '')}")

        if pq.match:
            hits = run(pq.match)
        else:
            hits = set(conv_rows) - run(pq.negative)
    finally:
        mem.close()
    with _hits_lock:
        _hits_cache[ck] = hits
        while len(_hits_cache) > 32:
            _hits_cache.popitem(last=False)
    return hits


def _conversation(con, key: str) -> dict:
    iid, chat = parse_key(key)
    idx = conversation_index(con)
    conv = idx.get((iid, chat))
    if conv is None and "%" in chat:   # tolerate a double-encoded key
        iid2, chat2 = parse_key(unquote(key))
        conv = idx.get((iid2, chat2))
    if conv is None:
        raise HTTPException(404, f"Conversation not found: {key}")
    return conv


def conversation_ids(con, conv: dict) -> list[int]:
    rows = con.execute(f"SELECT a.id, a.ts FROM artifacts a WHERE a.item_id = ? AND a.type = 'chat.message' "
                       f"AND {CHAT_EXPR} = ? ORDER BY a.id", (conv["item_id"], conv["chat"])).fetchall()
    return _order([(r[0], r[1]) for r in rows])


def _anchor(order_pos: dict, aid: int | None, name: str) -> int | None:
    if aid is None:
        return None
    if aid not in order_pos:
        raise HTTPException(404, f"{name}: message {aid} is not part of this conversation")
    return order_pos[aid]


@router.get("/cases/{c}/conversations/{key:path}/messages")
def conversation_messages(c: str, key: str, request: Request, around: int | None = None, before: int | None = None,
                          after: int | None = None, q: str | None = None, page: int = 1, page_size: int = 100,
                          tag: str | None = None):
    page = max(1, page or 1)
    page_size = min(MAX_PAGE_SIZE, max(1, page_size or 100))
    if sum(x is not None for x in (around, before, after)) > 1:
        raise HTTPException(400, "Use only one of around, before, after")
    with state_of(request).ro(c) as case:
        con = case.db
        conv = _conversation(con, key)
        ordered = conversation_ids(con, conv)
        pos = {aid: i for i, aid in enumerate(ordered)}
        out = {k: v for k, v in _public(conv).items() if k not in ("participants", "message_count", "first_ts",
                                                                     "last_ts", "vpath")}
        hits = None
        if q and q.strip():
            try:
                hits = message_hits(con, ordered, q)
            except QueryError as e:
                out["query_error"] = str(e)
        if tag and tag.strip():   # only messages carrying an artifact tag ("any" or tag ids), combined with q
            from analyser.features.artifact_tags import any_tagged, tag_filter
            tset: set[int] = set()
            if any_tagged(con):
                tw, tp = tag_filter(tag)
                for part in chunks(ordered):
                    tset.update(r[0] for r in con.execute(
                        f"SELECT a.id FROM artifacts a WHERE a.id IN ({qmarks(len(part))}) AND {tw}", (*part, *tp)))
            hits = tset if hits is None else (hits & tset)
        anchored = any(x is not None for x in (around, before, after))
        seq_list = ordered if (anchored or hits is None) else [a for a in ordered if a in hits]
        n = len(seq_list)
        if around is not None:
            i = _anchor(pos, around, "around")
            start = max(0, i - page_size // 2)
            end = min(n, start + page_size)
            start = max(0, end - page_size)
        elif before is not None:
            i = _anchor(pos, before, "before")
            start, end = max(0, i - page_size), i
        elif after is not None:
            i = _anchor(pos, after, "after")
            start, end = i + 1, min(n, i + 1 + page_size)
        else:
            start = min(n, (page - 1) * page_size)
            end = min(n, start + page_size)
        sl = seq_list[start:end]
        data: dict[int, tuple] = {}
        for part in chunks(sl):
            for aid, ts, d, loc in con.execute(
                    f"SELECT id, ts, data, locator FROM artifacts WHERE id IN ({qmarks(len(part))})", part):
                data[aid] = (ts, jloads(d, {}) or {}, loc)
        from analyser.features.artifact_tags import tags_of
        atags = tags_of(con, sl)
    items = []
    for aid in sl:
        ts, d, loc = data[aid]
        m = {"artifact_id": aid, "seq": pos[aid], "ts": iso(ts), "sender": d.get("sender"),
             "text": d.get("text") if d.get("text") is not None else "", "direction": direction(d, conv),
             "locator": loc}
        att = attachments_of(d)
        if att:
            m["attachments"] = att
        if d.get("forwarded_from"):
            m["forwarded_from"] = d["forwarded_from"]
        if hits is not None:
            m["hit"] = aid in hits
        if aid in atags:
            m["tags"] = [{"id": t["id"], "name": t["name"], "color": t["color"], "note": t["note"]} for t in atags[aid]]
        items.append(m)
    out.update(total=n, offset=start, has_more_before=start > 0, has_more_after=end < n, items=items)
    if hits is not None:
        out["hits"] = len(hits)
    return out


@router.get("/cases/{c}/artifacts/{aid}/conversation")
def artifact_conversation(c: str, aid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        r = con.execute(f"SELECT a.item_id, {CHAT_EXPR} FROM artifacts a WHERE a.id = ? AND a.type = 'chat.message'",
                        (aid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Chat message not found: {aid}")
        conv = conversation_index(con).get((r[0], r[1]))
        if conv is None:
            raise HTTPException(404, f"Chat message not found: {aid}")
        ordered = conversation_ids(con, conv)
    return {"key": make_key(r[0], r[1]), "chat": r[1], "display_name": conv["display_name"], "source_item_id": r[0],
            "seq": ordered.index(aid)}


# ================================================================ e-mail threads
_SEPARATOR = re.compile(
    r"^[ \t]*(?:-{2,}[ \t]*(?:original message|forwarded message|ursprüngliche nachricht|message d'origine|"
    r"weitergeleitete nachricht)[ \t]*-{2,}|_{10,}|on[ \t].{0,300}?wrote:[ \t]*$|am[ \t].{0,300}?schrieb.{0,60}:[ \t]*$|"
    r"(?:from|von|de):[ \t].+\n[ \t]*(?:sent|gesendet|envoyé|date|datum):)", re.I | re.M)
SNIPPET_LEN = 240


def snippet(text: str | None, limit: int = SNIPPET_LEN) -> str:
    """Opening of an e-mail body: the extractor's header block (From/To/Cc/Bcc/Date/Subject/Attachments, ended by
    the first blank line - see analyser/extract/mail.py), quoted '>' lines and quoted/forwarded history removed."""
    if not text:
        return ""
    head, sep, body = text.partition("\n\n")
    if sep and head.startswith("From:"):
        text = body
    m = _SEPARATOR.search(text)
    if m:
        text = text[: m.start()]
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    s = " ".join(" ".join(lines).split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def thread_view(con, thread_id: int) -> dict | None:
    rows = con.execute(
        "SELECT e.item_id, e.message_id, e.in_reply_to, e.refs, e.subject, e.from_addr, e.from_name, e.to_addrs, "
        "e.cc_addrs, e.sent_at, e.attachment_count, i.is_duplicate, i.dup_of, i.custodian_id, i.name "
        "FROM emails e JOIN items i ON i.id = e.item_id WHERE e.thread_id = ?", (thread_id,)).fetchall()
    if not rows:
        return None
    rows = [dict(zip(("item_id", "message_id", "in_reply_to", "refs", "subject", "from_addr", "from_name", "to",
                      "cc", "sent_at", "attachment_count", "is_duplicate", "dup_of", "custodian_id", "name"), r))
            for r in rows]
    # canonical item per Message-ID: first non-duplicate copy (lowest id)
    by_mid: dict[str, int] = {}
    for r in sorted(rows, key=lambda r: (bool(r["is_duplicate"]), r["item_id"])):
        for m in _ids(r["message_id"]):
            by_mid.setdefault(m, r["item_id"])
    canon = {r["item_id"]: (by_mid.get(_ids(r["message_id"])[0]) if _ids(r["message_id"]) else r["item_id"])
             for r in rows}
    parent: dict[int, int | None] = {}
    for r in rows:
        own = set(_ids(r["message_id"]))
        me = canon[r["item_id"]]
        irt = [m for m in _ids(r["in_reply_to"]) if m not in own]
        refs = [m for m in _ids(r["refs"]) if m not in own]
        # direct parent as declared: In-Reply-To, else the last References id (RFC 5322 3.6.4)
        declared = irt or refs[-1:]
        p, basis = None, None
        for m in irt:
            if m in by_mid and by_mid[m] != me:
                p, basis = by_mid[m], "in_reply_to"
                break
        if p is None:
            for m in reversed(refs):
                if m in by_mid and by_mid[m] != me:
                    p, basis = by_mid[m], "references"
                    break
        missing = bool(declared) and not any(m in by_mid and by_mid[m] != me for m in declared)
        parent[r["item_id"]] = p
        r.update(_parent=p, _basis=basis, _missing=missing)
    has_child = {p for p in parent.values() if p is not None}

    def depth(iid: int) -> int:
        d, seen, cur = 0, {iid}, parent.get(iid)
        while cur is not None and cur not in seen and d < 1000:
            seen.add(cur)
            d += 1
            cur = parent.get(canon.get(cur, cur))
        return d

    texts: dict[int, str] = {}
    ids = [r["item_id"] for r in rows]
    for part in chunks(ids):
        for rid, content in con.execute(f"SELECT rowid, content FROM fts_items WHERE rowid IN ({qmarks(len(part))})",
                                        part):
            texts[rid] = content or ""
    cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    rows.sort(key=lambda r: (r["sent_at"] is None, r["sent_at"] or 0.0, r["item_id"]))
    names: dict[str, str] = {}
    for r in rows:
        if r["from_addr"] and r["from_name"] and "@" not in r["from_name"]:
            names.setdefault(r["from_addr"].lower(), r["from_name"])
    participants, seen_p = [], set()
    items = []
    for r in rows:
        to, cc = jloads(r["to"], []) or [], jloads(r["cc"], []) or []
        for a in ([r["from_addr"]] if r["from_addr"] else []) + to + cc:
            al = str(a).lower()
            if al and al not in seen_p:
                seen_p.add(al)
                participants.append(f"{names[al]} <{al}>" if al in names else al)
        items.append({
            "item_id": r["item_id"], "name": r["name"], "message_id": r["message_id"], "sent_at": iso(r["sent_at"]),
            "from": r["from_addr"], "from_name": r["from_name"], "to": to, "cc": cc, "subject": r["subject"],
            "snippet": snippet(texts.get(r["item_id"])), "attachment_count": r["attachment_count"] or 0,
            "is_inclusive": canon[r["item_id"]] not in has_child, "in_reply_to_item": r["_parent"],
            "reply_basis": r["_basis"], "parent_missing": r["_missing"], "depth": depth(r["item_id"]),
            "is_duplicate": bool(r["is_duplicate"]), "dup_of": r["dup_of"], "custodian": cust.get(r["custodian_id"]),
        })
    first_subj = next((r["subject"] for r in rows if r["subject"]), "") or ""
    subject = _SUBJ_PREFIX.sub("", first_subj).strip() or first_subj
    mids = {canon[r["item_id"]] for r in rows}
    return {"thread_id": thread_id, "subject": subject, "participants": participants, "message_count": len(mids),
            "item_count": len(rows), "items": items}


@router.get("/cases/{c}/threads/{thread_id}")
def get_thread(c: str, thread_id: int, request: Request):
    with state_of(request).ro(c) as case:
        t = thread_view(case.db, thread_id)
    if t is None:
        raise HTTPException(404, f"Thread not found: {thread_id}")
    return t


@router.get("/cases/{c}/items/{iid}/thread")
def item_thread(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        r = case.db.execute("SELECT thread_id FROM emails WHERE item_id = ?", (iid,)).fetchone()
        if r is None or r[0] is None:
            raise HTTPException(404, f"Item {iid} is not an e-mail in a thread")
        t = thread_view(case.db, r[0])
    if t is None:
        raise HTTPException(404, f"Thread not found: {r[0]}")
    t["item_id"] = iid
    return t
