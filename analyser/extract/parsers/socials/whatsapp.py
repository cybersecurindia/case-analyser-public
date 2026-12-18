"""WhatsApp account-information reports.

Two families, both recognised by content:

* the account-information report a user requests in the app (Settings > Account > Request account info), HTML
  and/or JSON inside the downloaded ZIP: account (phone, push name, about, device), groups, contacts, settings;
* records produced by WhatsApp for a legal request ("Service WhatsApp", "Account Identifier", "Ip Addresses",
  "Connection Info", "Groups Info", "Address Book Info" with symmetric / asymmetric contacts, "Message Log" with
  sender / recipients / IP per message - metadata only, no content).

The layouts are parsed by label (label line followed by its value), so small layout changes do not break them.
JSON variants are walked generically: phone numbers, IP addresses, group subjects and contact lists are classified
by their key path. Validated against synthetic samples only (see tests/fixtures/socials).
"""
from __future__ import annotations

import html as _html
import re
from typing import Optional

from ..chats import normalise_party
from ._common import art, comm_fanout, is_ip, msg_art, parse_ts, result

PLATFORM = "WhatsApp"
_PHONE = re.compile(r"^\+?\d[\d \-()]{7,}\d$")

LE_MARKERS = ("account identifier", "symmetric contacts", "asymmetric contacts", "groups info", "connection info",
              "message log", "address book info", "ip addresses")
APP_MARKERS = ("request account info", "account information", "whatsapp account", "push name", "about")


def detect_text(hl: str) -> Optional[str]:
    if "whatsapp" not in hl:
        return None
    if sum(1 for m in LE_MARKERS if m in hl) >= 2:
        return "wa_report"
    if sum(1 for m in APP_MARKERS if m in hl) >= 2 and re.search(r"\+?\d[\d ]{9,}", hl):
        return "wa_report"
    return None


def detect_json(hl: str) -> Optional[str]:
    if re.search(r'"wa_[a-z_]+"\s*:', hl) or ('"whatsapp' in hl and re.search(r'"(groups?|contacts?)[a-z_]*"\s*:', hl)):
        return "wa_json"
    return None


def _lines(text: str) -> list[str]:
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    s = re.sub(r"(?i)<br\s*/?>|</(div|p|li|tr|td|th|h\d|span)>", "\n", s)
    s = _html.unescape(re.sub(r"<[^>]+>", " ", s))
    return [" ".join(x.split()) for x in s.splitlines() if x.strip()]


def _phone(v: str) -> Optional[str]:
    v = (v or "").strip()
    return normalise_party(v) if _PHONE.match(v) else None


SECTION = {"ip addresses": "ips", "connection info": "conn", "groups info": "groups", "owned groups": "groups",
           "participating groups": "groups", "address book info": "book", "symmetric contacts": "sym",
           "asymmetric contacts": "asym", "message log": "msgs", "call logs": "calls", "groups": "groups",
           "contacts": "sym", "account information": "conn", "device information": "conn"}
CONN_FIELDS = {"device id": "device_id", "app version": "app_version", "os version": "os_version",
               "os build number": "os_build", "device manufacturer": "manufacturer", "device model": "device_model",
               "online since": "online_since", "connection state": "connection_state", "last seen": "last_seen",
               "last ip": "last_ip", "push name": "push_name", "service start": "service_start",
               "phone number": "phone", "about": "about", "name": "push_name", "registered": "registered",
               "account identifier": "phone", "platform": "os_version", "device": "device_model"}
MSG_FIELDS = {"timestamp": "ts", "message id": "message_id", "sender": "sender", "recipients": "recipients",
              "sender ip": "sender_ip", "sender port": "sender_port", "sender device": "sender_device",
              "type": "type", "message style": "style", "message size": "size", "group id": "group_id"}
GROUP_FIELDS = {"id": "group_id", "creation": "created", "size": "size", "subject": "subject",
                "description": "description", "picture": "picture"}


def parse_report(text: str, name: str, limit: int) -> Optional[dict]:
    L = _lines(text)
    owner = None
    sec = None
    conn: dict = {}
    logins, groups, contacts, msgs = [], [], [], []
    cur_ip: dict = {}
    cur_group: dict = {}
    cur_msg: dict = {}
    i = 0
    n = len(L)
    while i < n:
        ln = L[i]
        low = ln.lower().rstrip(":")
        nxt = L[i + 1] if i + 1 < n else ""
        if low in SECTION:
            if cur_group:
                groups.append(cur_group)
                cur_group = {}
            if cur_msg:
                msgs.append(cur_msg)
                cur_msg = {}
            sec = SECTION[low]
            i += 1
            continue
        if low == "account identifier" and _phone(nxt):
            owner = _phone(nxt)
            i += 2
            continue
        if sec == "ips":
            if low == "time":
                cur_ip = {"ts_raw": nxt}
                i += 2
                continue
            if low in ("ip address", "ip") and is_ip(nxt):
                cur_ip["ip"] = nxt
                logins.append(cur_ip)
                cur_ip = {}
                i += 2
                continue
        if sec == "conn" and low in CONN_FIELDS and nxt and nxt.lower().rstrip(":") not in CONN_FIELDS:
            conn.setdefault(CONN_FIELDS[low], nxt)
            i += 2
            continue
        if sec == "groups" and low in GROUP_FIELDS:
            k = GROUP_FIELDS[low]
            if k in cur_group:
                groups.append(cur_group)
                cur_group = {}
            cur_group[k] = nxt
            i += 2
            continue
        if sec in ("sym", "asym"):
            for tok in re.split(r"[,;]\s*", ln):
                p = _phone(tok)
                if p:
                    contacts.append((p, "symmetric" if sec == "sym" else "asymmetric"))
            i += 1
            continue
        if sec == "msgs" and low in MSG_FIELDS:
            k = MSG_FIELDS[low]
            if k in cur_msg:
                msgs.append(cur_msg)
                cur_msg = {}
            cur_msg[k] = nxt
            i += 2
            continue
        i += 1
    if cur_group:
        groups.append(cur_group)
    if cur_msg:
        msgs.append(cur_msg)
    owner = owner or (_phone(conn.get("phone", "")) if conn.get("phone") else None)
    arts, comms, lines = [], [], []
    if owner or conn:
        arts.append(art("social.account", None, f"WhatsApp account {owner or ''}",
                        {"phone": owner, "username": owner, "name": conn.get("push_name"), **conn,
                         "source": "account information report"}, f"report:{name};account", PLATFORM))
        lines.append(f"Account: {owner} {conn}")
    for j, x in enumerate(logins[:limit]):
        ts, basis = parse_ts(x.get("ts_raw"))
        arts.append(art("account.login", ts, f"WhatsApp IP {x['ip']}", {"ip": x["ip"], "account": owner,
                                                                        "ts_raw": x.get("ts_raw"),
                                                                        "time_basis": basis}, f"report:{name};ip={j}",
                        PLATFORM))
        lines.append(f"IP {x.get('ts_raw')} {x['ip']}")
    if conn.get("last_ip") and is_ip(conn["last_ip"]):
        ts, basis = parse_ts(conn.get("last_seen"))
        arts.append(art("account.login", ts, f"WhatsApp last IP {conn['last_ip']}",
                        {"ip": conn["last_ip"], "action": "last seen", "device": conn.get("device_model"),
                         "account": owner, "time_basis": basis}, f"report:{name};last_ip", PLATFORM))
    for j, g in enumerate(groups[:limit]):
        ts, _b = parse_ts(g.get("created"))
        arts.append(art("social.group", ts, f"WhatsApp group: {g.get('subject') or g.get('group_id')}",
                        {**g, "account": owner}, f"report:{name};group={j}", PLATFORM))
        lines.append(f"Group {g}")
    seen = set()
    for j, (p, rel) in enumerate(contacts):
        if (p, rel) in seen or len(arts) >= limit:
            continue
        seen.add((p, rel))
        arts.append(art("contact", None, f"WhatsApp contact {p} ({rel})",
                        {"phones": [p], "name": p, "relation": rel, "app": PLATFORM, "account": owner},
                        f"report:{name};contact={j}", PLATFORM))
        lines.append(f"Contact {p} {rel}")
    for j, m in enumerate(msgs[:limit]):
        ts, basis = parse_ts(m.get("ts"))
        sender = _phone(m.get("sender", "")) or m.get("sender") or "(unknown)"
        rcpt = [(_phone(x) or x.strip()) for x in re.split(r"[,;]+", m.get("recipients") or "") if x.strip()]
        chat = m.get("group_id") or (rcpt[0] if len(rcpt) == 1 else ", ".join(rcpt[:3])) or "(unknown)"
        if sender == owner and rcpt and not m.get("group_id"):
            chat = rcpt[0]
        elif sender != owner and not m.get("group_id"):
            chat = sender
        idx = len(arts)
        arts.append(msg_art(PLATFORM, chat, sender, "", ts, f"report:{name};msg={j}", metadata_only=True,
                            message_id=m.get("message_id"), sender_ip=m.get("sender_ip"),
                            sender_port=m.get("sender_port"), sender_device=m.get("sender_device"),
                            message_type=m.get("type"), size=m.get("size"), recipients=rcpt, ts_raw=m.get("ts"),
                            time_basis=basis or None,
                            note="Message log record (metadata only - the provider does not disclose content)"))
        comm_fanout(comms, "chat", sender, rcpt, ts, idx, chat)
        if m.get("sender_ip") and is_ip(m["sender_ip"]):
            lines.append(f"Message {m.get('ts')} {sender} -> {rcpt} from {m['sender_ip']}")
    if not arts:
        return None
    return result(PLATFORM, "account information report", arts, comms, lines,
                  {"account": owner, "groups": len(groups), "contacts": len(seen), "ip_records": len(logins),
                   "message_log": len(msgs)})


# ---------------------------------------------------------------- JSON (generic walk)
def _walk(o, path=()):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from _walk(v, path + (str(k).lower(),))
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from _walk(v, path + (i,))
    else:
        yield path, o


def parse_json(obj, name: str, limit: int) -> Optional[dict]:
    owner = None
    acct: dict = {}
    groups: dict = {}
    contacts: list = []
    ips: list = []
    for path, v in _walk(obj):
        if v in (None, "") or isinstance(v, bool):
            continue
        sp = [p for p in path if isinstance(p, str)]
        last = sp[-1] if sp else ""
        joined = "/".join(sp)
        sv = str(v)
        if "group" in joined:
            key = tuple(p for p in path[: max(i for i, p in enumerate(path) if not isinstance(p, str) or "group" in p)
                                     + 1])
            g = groups.setdefault(key, {})
            if re.search(r"subject|name|title", last):
                g.setdefault("subject", sv)
            elif re.search(r"creat", last):
                g.setdefault("created", sv)
            elif re.search(r"size|count|participants?$", last) and sv.isdigit():
                g.setdefault("size", sv)
            elif re.search(r"\bid$|jid|group_id", last):
                g.setdefault("group_id", sv)
            elif "admin" in last or "owner" in last:
                g.setdefault("role", sv)
            continue
        if "contact" in joined and _phone(sv):
            contacts.append(_phone(sv))
            continue
        if is_ip(sv):
            ips.append((sv, joined, None))
            continue
        if re.search(r"phone|number|identifier", last) and _phone(sv) and not owner:
            owner = _phone(sv)
            continue
        if len(sp) <= 3 and len(sv) < 300 and not isinstance(v, (list, dict)):
            acct.setdefault(last or "value", sv)
    arts, lines = [], []
    if owner or acct:
        arts.append(art("social.account", None, f"WhatsApp account {owner or ''}",
                        {"phone": owner, "username": owner, "fields": dict(list(acct.items())[:60]),
                         "name": next((v for k, v in acct.items() if re.search(r"push|name", k)), None),
                         "source": "account information (JSON)"}, f"json:{name};account", PLATFORM))
    for j, (ip, where, _t) in enumerate(ips[:limit]):
        arts.append(art("account.login", None, f"WhatsApp IP {ip}", {"ip": ip, "field": where, "account": owner},
                        f"json:{name};ip={j}", PLATFORM))
    for j, g in enumerate(list(groups.values())[:limit]):
        if g.get("subject") or g.get("group_id"):
            ts, _b = parse_ts(g.get("created"))
            arts.append(art("social.group", ts, f"WhatsApp group: {g.get('subject') or g.get('group_id')}",
                            {**g, "account": owner}, f"json:{name};group={j}", PLATFORM))
    for j, p in enumerate(dict.fromkeys(contacts)):
        if len(arts) >= limit:
            break
        arts.append(art("contact", None, f"WhatsApp contact {p}", {"phones": [p], "name": p, "app": PLATFORM,
                                                                   "account": owner}, f"json:{name};contact={j}",
                        PLATFORM))
    if not arts:
        return None
    lines = [a["title"] for a in arts]
    return result(PLATFORM, "account information (JSON)", arts, None, lines, {"account": owner})
