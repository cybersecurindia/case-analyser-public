"""X / Twitter account archive (``data/*.js``: ``window.YTD.<section>.partN = [ ... ]``).

The section name comes from the assignment, not from the file name. Streamed (tweets.js and direct-messages.js can
be hundreds of MiB). Sections: tweets / deleted-tweets / note-tweet, direct messages (one-to-one and group),
follower / following / block / mute, ip-audit, account, profile, phone-number, contact (uploaded address book),
email-address-change, screen-name-change, device-token, connected-application, ni-devices.
Direct messages identify people by numeric account id (``x:<id>``); the account id of the archive owner is in
account.js.
"""
from __future__ import annotations

import re
from typing import Optional

from ._common import art, clip, comm_fanout, iter_json, msg_art, parse_ts, result

PLATFORM = "X"
PREFIX = re.compile(rb"^\s*window\.YTD\.([A-Za-z0-9_]+)\.part\d+\s*=\s*", re.S)


def detect(head: bytes) -> Optional[str]:
    m = PREFIX.match(head.lstrip(b"\xef\xbb\xbf"))
    return "x:" + m.group(1).decode() if m else None


class _Skip:
    """File-like view of an archive .js file after its ``window.YTD.x.part0 =`` prefix."""

    def __init__(self, f):
        self.f = f
        head = f.read(4096).lstrip(b"\xef\xbb\xbf")
        m = PREFIX.match(head)
        self.buf = head[m.end():] if m else head

    def read(self, n=-1):
        if self.buf:
            b, self.buf = self.buf, b""
            return b + (self.f.read(n - len(b)) if n and n > len(b) else b"")
        return self.f.read(n)


def _ts(v):
    return parse_ts(_x_date(v))


def _x_date(v):
    # "Wed Oct 10 20:19:24 +0000 2018" -> ISO
    if isinstance(v, str):
        m = re.match(r"\w{3} (\w{3}) (\d{1,2}) (\d\d:\d\d:\d\d) ([+-]\d{4}) (\d{4})$", v.strip())
        if m:
            mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"].index(m.group(1)) + 1
            return f"{m.group(5)}-{mon:02d}-{int(m.group(2)):02d}T{m.group(3)}{m.group(4)[:3]}:{m.group(4)[3:]}"
    return v


def parse(opener, section: str, name: str, limit: int) -> Optional[dict]:
    sec = section.lower()
    arts, comms, lines = [], [], []
    with opener() as f:
        for _k, el, is_el in iter_json(_Skip(f)):
            if len(arts) >= limit:
                break
            if not is_el or not isinstance(el, dict):
                continue
            for inner_key, v in el.items():
                if isinstance(v, dict):
                    _one(sec, inner_key, v, arts, comms, lines, name, limit)
    if not arts:
        return None
    return result(PLATFORM, f"archive section {section}", arts, comms, lines, {"x_section": section})


def _one(sec, key, v, arts, comms, lines, name, limit):
    k = key.lower()
    if k in ("tweet", "notetweet") or sec in ("tweets", "tweet", "deleted_tweets", "note_tweet"):
        tid = v.get("id_str") or v.get("id") or v.get("noteTweetId")
        text = v.get("full_text") or v.get("text") or (v.get("core") or {}).get("text") or ""
        ts, basis = _ts(v.get("created_at") or v.get("createdAt"))
        ents = v.get("entities") or {}
        mentions = ["@" + m.get("screen_name") for m in ents.get("user_mentions") or [] if m.get("screen_name")]
        media = [m.get("media_url_https") or m.get("media_url") for m in
                 ((v.get("extended_entities") or {}).get("media") or ents.get("media") or []) if isinstance(m, dict)]
        urls = [u.get("expanded_url") for u in ents.get("urls") or [] if isinstance(u, dict)]
        arts.append(art("social.post", ts, f"Post: {clip(text, 120)}",
                        {"text": text, "post_id": tid, "reply_to": v.get("in_reply_to_screen_name"),
                         "mentions": mentions, "attachments": [m for m in media if m], "urls": [u for u in urls if u],
                         "deleted": True if "deleted" in sec else None, "retweets": v.get("retweet_count"),
                         "likes": v.get("favorite_count"), "client": re.sub(r"<[^>]+>", "", v.get("source") or ""),
                         "time_basis": basis}, f"{sec}:{tid}", PLATFORM))
        lines.append(text)
        return
    if k == "dmconversation":
        cid = str(v.get("conversationId") or "")
        parts = set(cid.split("-")) if re.fullmatch(r"\d+-\d+", cid) else set()
        msgs = [m for m in v.get("messages") or [] if isinstance(m, dict)]
        for m in msgs:
            for mk, mv in m.items():
                if isinstance(mv, dict):
                    for p in (mv.get("senderId"), mv.get("recipientId"), mv.get("initiatingUserId")):
                        if p:
                            parts.add(str(p))
                    for p in mv.get("userIds") or mv.get("participantsSnapshot") or []:
                        parts.add(str(p))
        people = sorted("x:" + p for p in parts)
        group = "group" in sec or len(parts) > 2
        chat = v.get("name") or f"DM {cid}"
        for i, m in enumerate(msgs):
            if len(arts) >= limit:
                break
            for mk, mv in m.items():
                if not isinstance(mv, dict):
                    continue
                ts, basis = _ts(mv.get("createdAt"))
                if mk == "messageCreate":
                    sender = "x:" + str(mv.get("senderId"))
                    text = mv.get("text") or ""
                    idx = len(arts)
                    arts.append(msg_art(PLATFORM, chat, sender, text, ts, f"dm:{cid};id={mv.get('id')}",
                                        attachments=[u for u in mv.get("mediaUrls") or [] if u],
                                        urls=[u.get("expanded") for u in mv.get("urls") or [] if isinstance(u, dict)],
                                        recipient=("x:" + str(mv["recipientId"])) if mv.get("recipientId") else None,
                                        reactions=[r.get("reactionKey") for r in mv.get("reactions") or []
                                                   if isinstance(r, dict)], conversation_id=cid,
                                        chat_type="group" if group else "direct", time_basis=basis))
                    comm_fanout(comms, "chat", sender, people, ts, idx, chat)
                    lines.append(f"{sender}: {text}")
                elif mk in ("joinConversation", "participantsJoin", "participantsLeave", "conversationNameUpdate"):
                    who = mv.get("initiatingUserId") or mv.get("userId")
                    arts.append(msg_art(PLATFORM, chat, "x:" + str(who) if who else "(system)",
                                        f"[{mk}] {mv.get('name') or ', '.join(map(str, mv.get('userIds') or []))}",
                                        ts, f"dm:{cid};event={i}", system=True, conversation_id=cid,
                                        chat_type="group" if group else "direct", time_basis=basis))
        return
    if k in ("follower", "following", "blocking", "muting"):
        aid = v.get("accountId")
        arts.append(art("social.connection", None, f"{k}: x:{aid}",
                        {"relation": k, "name": f"x:{aid}", "account_id": aid, "href": v.get("userLink")},
                        f"{k}:{aid}", PLATFORM))
        return
    if k == "ipaudit":
        ts, basis = _ts(v.get("createdAt"))
        arts.append(art("account.login", ts, f"X login IP {v.get('loginIp')}",
                        {"ip": v.get("loginIp"), "account_id": v.get("accountId"), "action": "login (ip-audit)",
                         "time_basis": basis}, f"ip-audit:{len(arts)}", PLATFORM))
        lines.append(f"{v.get('createdAt')} {v.get('loginIp')}")
        return
    if k == "account":
        ts, basis = _ts(v.get("createdAt"))
        arts.append(art("social.account", ts, f"X account @{v.get('username')}",
                        {"username": v.get("username"), "name": v.get("accountDisplayName"), "email": v.get("email"),
                         "account_id": v.get("accountId"), "created_via": v.get("createdVia"),
                         "registered": v.get("createdAt"), "source": "account.js"}, "account", PLATFORM))
        lines.append(f"@{v.get('username')} {v.get('email')} id {v.get('accountId')}")
        return
    if k == "profile":
        d = v.get("description") or {}
        arts.append(art("social.account", None, "X profile",
                        {"bio": d.get("bio"), "location": d.get("location"), "website": d.get("website"),
                         "avatar": v.get("avatarMediaUrl"), "source": "profile.js"}, "profile", PLATFORM))
        return
    if k == "device" and v.get("phoneNumber"):
        arts.append(art("social.account", None, f"X phone {v['phoneNumber']}",
                        {"phone": v["phoneNumber"], "source": "phone-number.js"}, "phone", PLATFORM))
        return
    if k == "contact":
        arts.append(art("contact", None, f"Uploaded contact: {' '.join(v.get('emails') or v.get('phoneNumbers') or [])}",
                        {"name": v.get("name") or " ".join((v.get("emails") or []) + (v.get("phoneNumbers") or [])),
                         "emails": v.get("emails"), "phones": v.get("phoneNumbers"), "app": PLATFORM},
                        f"contact:{v.get('id') or len(arts)}", PLATFORM))
        return
    if k in ("emailaddresschange", "screennamechange"):
        ch = v.get("emailChange") or v.get("screenNameChange") or {}
        ts, basis = _ts(ch.get("changedAt"))
        arts.append(art("social.record", ts, f"{key}: {ch.get('changedFrom')} -> {ch.get('changedTo')}",
                        {"section": key, "from": ch.get("changedFrom"), "to": ch.get("changedTo"),
                         "time_basis": basis}, f"{k}:{len(arts)}", PLATFORM))
        return
    if k in ("devicetoken", "nidevicesresponse", "connectedapplication", "messagingdevice"):
        ts, basis = _ts(v.get("createdDate") or v.get("approvedAt") or v.get("createdAt"))
        arts.append(art("account.device", ts, f"X {key}: {clip(str(v.get('clientApplicationName') or v.get('name') or v.get('deviceType') or ''), 80)}",
                        {"section": key, "device": v.get("clientApplicationName") or v.get("name") or v.get("deviceType"),
                         "raw": v, "time_basis": basis}, f"{k}:{len(arts)}", PLATFORM))
