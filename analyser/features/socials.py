"""Social / messaging account exports (artifacts written by analyser/extract/parsers/socials).

Every artifact has a locator starting with ``socials:<platform>:`` and ``data.platform``. An ACCOUNT is the set of
socials artifacts of one platform under one export root in one evidence (export root = the folder named like
``facebook-<user>-<date>``, ``instagram-...``, ``twitter-...``, ``mydata~...``, else the folder above the export's
fixed sub-folders, else the file's folder). Read-only; nothing is written.

  GET /api/cases/{c}/socials/accounts                       accounts found: platform, identifiers, export date
                                                            (DERIVED from the folder name when present), counts per
                                                            tab, first/last record, encrypted sources
  GET /api/cases/{c}/socials/conversations?account=         chats of the account (keys for /conversations/{key})
  GET /api/cases/{c}/socials/records?account=&tab=&q=&page= contacts | logins | posts | locations | messages | all;
                                                            message rows carry linked_items (attachments found in
                                                            the case by path)
  GET /api/cases/{c}/socials/profile?account=               PROFILE (DERIVED): names, usernames, e-mails, phones,
                                                            IPs, devices / user agents with first/last seen + sources
  GET /api/cases/{c}/socials/attachments?artifact_id=       attachment paths of a record resolved to case items
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from collections import defaultdict

from fastapi import APIRouter, HTTPException, Request

from analyser.api.state import state_of
from analyser.api.util import iso, qmarks

router = APIRouter()

SO = "a.locator LIKE 'socials:%'"
MAX_PAGE = 1000
TABS = {
    "messages": ("chat.message",),
    "contacts": ("contact", "social.connection", "social.group"),
    "logins": ("account.login", "account.device"),
    "posts": ("social.post", "social.comment", "social.search", "social.record"),
    "locations": ("media.gps",),
    "profile": ("social.account",),
}
ALL_TYPES = tuple(t for ts in TABS.values() for t in ts)
ROOT_RX = re.compile(r"(?i)^(facebook|instagram|meta|twitter|x)[-_].+|^mydata[~_-].+|^whatsapp[-_ ]?.*|"
                     r"^DataExport_.+|^signal[-_].*")
MARKERS = {
    "Facebook": {"your_activity_across_facebook", "your_facebook_activity", "messages", "personal_information",
                 "security_and_login_information", "connections", "logged_information", "ads_information",
                 "apps_and_websites_off_of_facebook", "preferences", "profile_information", "friends",
                 "comments_and_reactions", "posts", "search", "location", "your_topics", "activity_messages"},
    "X": {"data", "assets"},
    "Snapchat": {"json", "html"},
    "Signal": {"sql"},
}
MARKERS["Instagram"] = MARKERS["Facebook"] | {"your_instagram_activity", "followers_and_following",
                                              "information_about_you", "media"}
DERIVED_NOTE = ("DERIVED from the account data export: values recorded by the platform (profile, logins, sessions, "
                "address book) and identifiers seen in messages. Each value links to the records it came from; "
                "verify before relying on it.")


def _d(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except (ValueError, TypeError):
        return {}
    return v if isinstance(v, dict) else {}


def _segs(vpath: str) -> tuple[str, list[str]]:
    pre, _, rest = vpath.partition(":/")
    return pre + ":/", [s for s in re.split(r"/|!/", rest) if s]


def export_root(vpath: str, platform: str) -> str:
    pre, seg = _segs(vpath)
    dirs = seg[:-1]
    for i in range(len(dirs) - 1, -1, -1):
        if ROOT_RX.match(dirs[i]):
            return pre + "/".join(dirs[: i + 1])
    marks = MARKERS.get(platform)
    if marks:
        for i, s in enumerate(dirs):
            if s.lower() in marks:
                return pre + "/".join(dirs[:i])
    return pre + "/".join(dirs)


def export_date(root: str) -> tuple[str | None, str | None]:
    name = root.rstrip("/").rsplit("/", 1)[-1]
    m = re.search(r"(20\d\d)-(\d\d)-(\d\d)", name)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}", f"date in the export folder name '{name}'"
    m = re.search(r"mydata~(\d{10})", name, re.I)
    if m:
        d = _dt.datetime.fromtimestamp(int(m.group(1)), _dt.timezone.utc)
        return d.strftime("%Y-%m-%d"), f"epoch in the export folder name '{name}'"
    return None, None


def _accounts(con, evidence_id: int | None = None) -> dict:
    """{account_key: {...}} computed from the socials artifacts (grouped per item, then per export root)."""
    w, p = "", []
    if evidence_id is not None:
        w, p = " AND i.evidence_id = ?", [evidence_id]
    rows = con.execute(
        f"SELECT a.item_id, i.vpath, i.evidence_id, COALESCE(json_extract(a.data, '$.platform'), '?'), a.type, "
        f"COUNT(*), MIN(a.ts), MAX(a.ts) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {SO}{w} "
        f"GROUP BY a.item_id, 4, a.type", p).fetchall()
    acc: dict = {}
    enc = con.execute(
        f"SELECT i.id, i.vpath, i.evidence_id, COALESCE(json_extract(i.meta, '$.social_platform'), '?'), "
        f"i.status_detail, json_extract(i.meta, '$.support_note') FROM items i WHERE i.status = 'encrypted' AND "
        f"json_extract(i.meta, '$.social_encrypted') = 1{w}", p).fetchall()
    for iid, vpath, ev, plat, detail, note in enc:
        a = _acc(acc, plat, ev, export_root(vpath, plat))
        a["items"].add(iid)
        a["encrypted"].append({"item_id": iid, "name": vpath.rsplit("/", 1)[-1], "detail": detail, "note": note})
    for iid, vpath, ev, plat, typ, n, t1, t2 in rows:
        a = _acc(acc, plat, ev, export_root(vpath, plat))
        a["items"].add(iid)
        a["by_type"][typ] += n
        for tab, types in TABS.items():
            if typ in types and tab != "profile":
                a["counts"][tab] += n
        if t1 is not None:
            a["first"] = t1 if a["first"] is None else min(a["first"], t1)
        if t2 is not None:
            a["last"] = t2 if a["last"] is None else max(a["last"], t2)
    return acc


def _acc(acc: dict, plat: str, ev: int, root: str) -> dict:
    key = f"{plat}|{ev}|{root}"
    a = acc.get(key)
    if a is None:
        ed, basis = export_date(root)
        a = acc[key] = {"key": key, "platform": plat, "evidence_id": ev, "root": root,
                        "root_name": root.rstrip("/").rsplit("/", 1)[-1] or root, "export_date": ed,
                        "export_date_basis": basis, "items": set(), "by_type": defaultdict(int),
                        "counts": {t: 0 for t in TABS if t != "profile"}, "first": None, "last": None,
                        "identifiers": {}, "encrypted": [], "kinds": set()}
    return a


def _ids(con, a: dict) -> None:
    ids: dict = defaultdict(list)
    q = qmarks(len(a["items"]))
    for data, iid in con.execute(
            f"SELECT a.data, a.item_id FROM artifacts a JOIN items i ON i.id = a.item_id "
            f"WHERE a.type = 'social.account' AND {SO} AND a.item_id IN ({q})", list(a["items"])):
        d = _d(data)
        for k, kind in (("username", "username"), ("name", "name"), ("email", "email"), ("phone", "phone"),
                        ("account_id", "account_id"), ("user_id", "account_id"), ("aci", "account_id")):
            v = d.get(k)
            if v not in (None, "") and str(v) not in ids[kind]:
                ids[kind].append(str(v))
        for k, kind in (("emails", "email"), ("phones", "phone")):
            for v in d.get(k) or []:
                if v and str(v) not in ids[kind]:
                    ids[kind].append(str(v))
    a["identifiers"] = dict(ids)


def _pub(a: dict) -> dict:
    out = {k: v for k, v in a.items() if k not in ("items", "by_type", "kinds")}
    out["items"] = len(a["items"])
    out["by_type"] = dict(a["by_type"])
    out["first"], out["last"] = iso(a["first"]), iso(a["last"])
    out["records"] = sum(a["by_type"].values())
    return out


def _account(con, key: str) -> dict:
    try:
        plat, ev, _root = key.split("|", 2)
        ev_id = int(ev)
    except ValueError:
        raise HTTPException(400, "bad account key") from None
    acc = _accounts(con, ev_id)
    a = acc.get(key)
    if not a:
        raise HTTPException(404, "account not found")
    return a


def accounts(con, evidence_id: int | None = None) -> list[dict]:
    acc = _accounts(con, evidence_id)
    labels = {r[0]: r[1] for r in con.execute("SELECT id, label FROM evidence")}
    out = []
    for a in acc.values():
        _ids(con, a)
        p = _pub(a)
        p["evidence_label"] = labels.get(a["evidence_id"])
        out.append(p)
    out.sort(key=lambda x: (x["platform"], x["evidence_id"], x["root"]))
    return out


@router.get("/cases/{c}/socials/accounts")
def get_accounts(c: str, request: Request, evidence_id: int | None = None):
    with state_of(request).ro(c) as case:
        items = accounts(case.db, evidence_id)
    return {"items": items, "derived_note": "Accounts are grouped by platform and export folder (derived); the export "
                                            "date comes from the export folder name when present.",
            "tabs": {k: list(v) for k, v in TABS.items()}}


# ======================================================================= conversations
@router.get("/cases/{c}/socials/conversations")
def get_conversations(c: str, request: Request, account: str):
    from analyser.features.conversations import make_key
    with state_of(request).ro(c) as case:
        a = _account(case.db, account)
        q = qmarks(len(a["items"]))
        rows = case.db.execute(
            f"SELECT a.item_id, COALESCE(CAST(json_extract(a.data, '$.chat') AS TEXT), ''), COUNT(*), MIN(a.ts), "
            f"MAX(a.ts), MAX(json_extract(a.data, '$.chat_type')), "
            f"SUM(CASE WHEN json_extract(a.data, '$.attachments') IS NOT NULL THEN 1 ELSE 0 END), "
            f"GROUP_CONCAT(DISTINCT json_extract(a.data, '$.sender')) "
            f"FROM artifacts a WHERE a.type = 'chat.message' AND {SO} AND a.item_id IN ({q}) "
            f"GROUP BY a.item_id, 2 ORDER BY MAX(a.ts) DESC", list(a["items"])).fetchall()
    return {"items": [{"key": make_key(iid, ch), "item_id": iid, "chat": ch or "(no name)", "message_count": n,
                       "first_ts": iso(t1), "last_ts": iso(t2), "chat_type": ct, "with_attachments": na,
                       "participants": (snd or "").split(",")[:12]}
                      for iid, ch, n, t1, t2, ct, na, snd in rows]}


# ======================================================================= records
def _linked(con, ev: int, paths: list) -> list[dict]:
    out = []
    for p in paths or []:
        if not isinstance(p, str) or p.startswith(("http://", "https://")) or not p.strip():
            continue
        rel = p.replace("\\", "/").lstrip("~").lstrip("/")
        base = rel.rsplit("/", 1)[-1]
        if not base:
            continue
        tail = rel.split("/")[-4:]
        for iid, name, vpath in con.execute("SELECT id, name, vpath FROM items WHERE evidence_id = ? AND name = ? "
                                            "AND is_dir = 0 LIMIT 50", (ev, base)):
            vp = vpath.replace("!/", "/")
            if vp.endswith("/" + rel) or vp.endswith("/".join(tail)):
                out.append({"item_id": iid, "name": name, "path": p,
                            "basis": "same relative path" if vp.endswith("/" + rel) else "same last path parts"})
                break
    return out


@router.get("/cases/{c}/socials/records")
def get_records(c: str, request: Request, account: str, tab: str = "all", type: str | None = None,
                q: str | None = None, page: int = 1, page_size: int = 100):
    page, page_size = max(1, page), min(MAX_PAGE, max(1, page_size))
    types = list(ALL_TYPES if tab == "all" else TABS.get(tab, ()))
    if not types:
        raise HTTPException(400, f"unknown tab {tab}")
    if type:
        want = [t for t in type.split(",") if t in types]
        types = want or types
    with state_of(request).ro(c) as case:
        con = case.db
        a = _account(con, account)
        w = [f"a.item_id IN ({qmarks(len(a['items']))})", f"a.type IN ({qmarks(len(types))})", SO]
        p: list = [*a["items"], *types]
        if q:
            w.append("(a.title LIKE ? OR a.data LIKE ?)")
            p += [f"%{q}%", f"%{q}%"]
        where = " AND ".join(w)
        total = con.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {where}", p).fetchone()[0]
        facets = dict(con.execute(f"SELECT a.type, COUNT(*) FROM artifacts a WHERE {where} GROUP BY a.type", p)
                      .fetchall())
        rows = con.execute(f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, a.locator, i.name FROM artifacts a "
                           f"JOIN items i ON i.id = a.item_id WHERE {where} ORDER BY a.ts IS NULL, a.ts DESC, a.id "
                           f"LIMIT ? OFFSET ?", [*p, page_size, (page - 1) * page_size]).fetchall()
        items = []
        for aid, iid, typ, ts, title, data, loc, name in rows:
            d = _d(data)
            r = {"artifact_id": aid, "item_id": iid, "item_name": name, "type": typ, "ts": iso(ts), "title": title,
                 "data": d, "locator": loc}
            if d.get("attachments"):
                r["linked_items"] = _linked(con, a["evidence_id"], d["attachments"][:10])
            items.append(r)
    return {"total": total, "page": page, "page_size": page_size, "facets": facets, "items": items}


@router.get("/cases/{c}/socials/attachments")
def get_attachments(c: str, request: Request, artifact_id: int):
    with state_of(request).ro(c) as case:
        r = case.db.execute(f"SELECT a.data, i.evidence_id FROM artifacts a JOIN items i ON i.id = a.item_id "
                            f"WHERE a.id = ? AND {SO}", (artifact_id,)).fetchone()
        if not r:
            raise HTTPException(404, "record not found")
        d = _d(r[0])
        paths = d.get("attachments") or []
        linked = _linked(case.db, r[1], paths)
    found = {x["path"] for x in linked}
    return {"items": linked, "not_found": [p for p in paths if p not in found]}


# ======================================================================= profile
KIND_LABEL = {"name": "Names", "username": "Usernames / handles", "email": "E-mail addresses",
              "phone": "Phone numbers", "account_id": "Account IDs", "ip": "IP addresses",
              "device": "Devices / user agents"}


def _norm(kind: str, v: str) -> str:
    v = " ".join(str(v).split())
    if kind == "phone":
        dgt = re.sub(r"\D", "", v)
        return dgt[-10:] if len(dgt) >= 10 else dgt
    return v.lower() if kind in ("email", "username", "ip") else v.casefold()


def profile(con, a: dict) -> dict:
    vals: dict = {}

    def add(kind, value, ts, src):
        if value in (None, "") or isinstance(value, (dict, list)) or len(str(value)) > 300:
            return
        value = " ".join(str(value).split())
        k = (kind, _norm(kind, value))
        e = vals.get(k)
        if e is None:
            e = vals[k] = {"kind": kind, "value": value, "first_seen": None, "last_seen": None, "count": 0,
                           "sources": []}
        e["count"] += 1
        if ts is not None:
            e["first_seen"] = ts if e["first_seen"] is None else min(e["first_seen"], ts)
            e["last_seen"] = ts if e["last_seen"] is None else max(e["last_seen"], ts)
        if len(e["sources"]) < 10 and not any(s["artifact_id"] == src["artifact_id"] for s in e["sources"]):
            e["sources"].append(src)

    q = qmarks(len(a["items"]))
    types = ("social.account", "account.login", "account.device")
    for aid, iid, typ, ts, title, data in con.execute(
            f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data FROM artifacts a WHERE {SO} AND "
            f"a.item_id IN ({q}) AND a.type IN ({qmarks(len(types))}) ORDER BY a.id", [*a["items"], *types]):
        d = _d(data)
        src = {"artifact_id": aid, "item_id": iid, "type": typ, "label": title}
        if typ == "social.account":
            for k in ("name", "username", "email", "phone"):
                add(k, d.get(k), ts, src)
            for k in ("account_id", "user_id", "aci"):
                add("account_id", d.get(k), ts, src)
            for e in d.get("emails") or []:
                add("email", e, ts, src)
            for p in d.get("phones") or []:
                add("phone", p, ts, src)
            for k in ("last_ip", "registration_ip"):
                add("ip", d.get(k), ts, src)
            add("device", d.get("device_model"), ts, src)
        else:
            add("ip", d.get("ip"), ts, src)
            add("device", d.get("device") or d.get("user_agent"), ts, src)
            if d.get("device") and d.get("user_agent"):
                add("device", d["user_agent"], ts, src)
    groups = []
    for k, label in KIND_LABEL.items():
        vs = [v for (kind, _), v in vals.items() if kind == k]
        vs.sort(key=lambda v: (-v["count"], v["value"].casefold()))
        for v in vs:
            v["first_seen"], v["last_seen"] = iso(v["first_seen"]), iso(v["last_seen"])
        if vs:
            groups.append({"kind": k, "label": label, "values": vs})
    return {"derived": True, "basis": DERIVED_NOTE, "groups": groups,
            "total_values": sum(len(g["values"]) for g in groups)}


@router.get("/cases/{c}/socials/profile")
def get_profile(c: str, request: Request, account: str):
    with state_of(request).ro(c) as case:
        a = _account(case.db, account)
        return profile(case.db, a)
