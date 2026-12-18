"""Telegram Desktop full account export (result.json, machine-readable JSON): account-level sections.

Chats are parsed by the existing Telegram parser (analyser/extract/parsers/chats.parse_telegram); this adds
personal_information (profile), contacts, frequent_contacts, sessions and web_sessions (IP, device, app, region),
other_data. Only exports that contain at least one account-level section are claimed: single-chat exports stay
with the chat parser.
"""
from __future__ import annotations

import re
from typing import Optional

from ._common import art, is_ip, num_ts, parse_ts, result

PLATFORM = "Telegram"


def detect(hl: str) -> Optional[str]:
    if re.search(r'"(personal_information|frequent_contacts|web_sessions)"\s*:', hl) or \
            (re.search(r'"(contacts|sessions)"\s*:\s*\{', hl) and '"about"' in hl):
        return "tg_account"
    return None


def _t(r: dict, *keys):
    for k in keys:
        if r.get(k + "_unixtime"):
            return num_ts(r[k + "_unixtime"]), "utc"
        if r.get(k):
            ts, b = parse_ts(r[k])
            if ts:
                return ts, b
    return None, ""


def parse(obj, name: str, limit: int) -> Optional[dict]:
    if not isinstance(obj, dict):
        return None
    from ..chats import parse_telegram
    arts, comms, text, m = parse_telegram(obj, name, limit)
    for a in arts:                         # grouped with the account's other records on the Socials page
        a["locator"] = "socials:telegram:" + (a.get("locator") or "")
        a["data"]["platform"] = PLATFORM
    lines = [text] if text else []
    pi = obj.get("personal_information") or {}
    owner = None
    if isinstance(pi, dict) and pi:
        owner = " ".join(x for x in (pi.get("first_name"), pi.get("last_name")) if x) or None
        arts.append(art("social.account", None, f"Telegram account {owner or ''}",
                        {"name": owner, "phone": pi.get("phone_number"), "username": pi.get("username"),
                         "user_id": pi.get("user_id"), "bio": pi.get("bio"), "source": "personal_information"},
                        "personal_information", PLATFORM))
        lines.append(f"Account: {owner} {pi.get('phone_number')} @{pi.get('username')}")
    for sec in ("contacts", "frequent_contacts"):
        v = obj.get(sec)
        lst = v.get("list") if isinstance(v, dict) else v if isinstance(v, list) else []
        for i, c in enumerate(lst or []):
            if len(arts) >= limit or not isinstance(c, dict):
                continue
            nm = " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x) or c.get("name") or ""
            ts, b = _t(c, "date")
            if sec == "contacts":
                arts.append(art("contact", ts, f"Telegram contact {nm} {c.get('phone_number') or ''}",
                                {"name": nm, "phones": [c["phone_number"]] if c.get("phone_number") else [],
                                 "user_id": c.get("user_id"), "app": PLATFORM, "account": owner, "time_basis": b},
                                f"contacts;n={i}", PLATFORM))
            else:
                arts.append(art("social.connection", None, f"Frequent contact {nm} ({c.get('category')})",
                                {"relation": "frequent contact", "name": nm, "id": c.get("id"),
                                 "category": c.get("category"), "rating": c.get("rating")},
                                f"frequent_contacts;n={i}", PLATFORM))
            lines.append(f"{sec}: {nm} {c.get('phone_number') or ''}")
    for sec in ("sessions", "web_sessions"):
        v = obj.get(sec)
        lst = v.get("list") if isinstance(v, dict) else v if isinstance(v, list) else []
        for i, s in enumerate(lst or []):
            if len(arts) >= limit or not isinstance(s, dict):
                continue
            ip = s.get("last_ip") or s.get("ip")
            ts, b = _t(s, "last_active")
            first_ts, _b = _t(s, "created")
            dev = " ".join(str(s.get(k)) for k in ("device_model", "platform", "system_version") if s.get(k)) or \
                s.get("browser")
            arts.append(art("account.login", ts, f"Telegram session {ip or ''} {dev or ''}",
                            {"ip": ip if is_ip(str(ip or "")) else ip, "device": dev,
                             "app": " ".join(str(s.get(k)) for k in ("application_name", "application_version",
                                                                     "bot_username") if s.get(k)),
                             "place": ", ".join(str(s.get(k)) for k in ("last_region", "last_country", "region")
                                                if s.get(k)),
                             "created": s.get("created"), "action": sec.replace("_", " "), "account": owner,
                             "first_seen_ts": first_ts, "time_basis": b}, f"{sec};n={i}", PLATFORM))
            lines.append(f"{sec}: {s.get('last_active')} {ip} {dev}")
    if not arts:
        return None
    r = result(PLATFORM, "account export", arts, comms, lines, {"owner": owner, **{k: v for k, v in m.items()
                                                                                    if k != "app"}})
    r["meta"]["app"] = "Telegram"
    return r
