"""Meta "Download your information" (Facebook, Messenger, Instagram) — JSON and HTML variants.

Recognised by structure (folder and file names, and Instagram's field labels, are localised):

* messages — ``{"participants": [...], "messages": [{"sender_name", "timestamp_ms", "content", "photos": [{"uri"}]..}]}``
  (Facebook / Instagram), the 2024 end-to-end-encrypted Messenger export ``{"participants": [...], "threadName",
  "messages": [{"senderName", "timestamp", "text", "media": [{"uri"}]}]}`` and the HTML exports (2022+ ``_a6-g``
  blocks and the older ``message_header`` layout). Messages are streamed; attachment URIs are kept so the Socials
  feature can link them to the exported photo/video files by path.
* account records — top-level ``*_v2`` keys (Facebook) and ``string_map_data`` / ``string_list_data`` records
  (Instagram): profile, friends / followers / following, logins and sessions (IP, user agent, cookie), searches,
  comments, posts, address book, location history.

Meta JSON writes every UTF-8 byte as its own ``\\u00XX`` escape; strings are repaired with fix_mojibake().
"""
from __future__ import annotations

import html as _html
import re
from typing import Optional

from ._common import (EMAIL_RE, art, clip, comm_fanout, first, fix_mojibake, fix_tree, is_ip, is_ua, iter_json,
                      latlng, msg_art, num_ts, parse_ts, result, ts_of)

ATTACH_KEYS = ("photos", "videos", "audio_files", "files", "gifs", "media")


# ====================================================================== detection
def detect_json(hl: str) -> Optional[str]:
    """hl = lower-cased head text of a JSON document."""
    if '"participants"' in hl and '"messages"' in hl and re.search(
            r'"(sender_name|sendername|timestamp_ms|thread_path|threadname|is_still_participant)"', hl):
        return "meta_messages"
    if re.search(r'"(profile_v2|friends_v2|received_requests_v2|sent_requests_v2|deleted_friends_v2|'
                 r'rejected_requests_v2|removed_friends_v2|following_v2|followers_v2|who_you_follow_v2|'
                 r'account_activity_v2|account_accesses_v2|used_ip_address_v2|active_sessions_v2|'
                 r'recognized_devices_v2|searches_v2|comments_v2|location_history_v2|last_location_v2|'
                 r'primary_location_v2|address_book_v2|group_posts_v2|logins_and_logouts_v2)"\s*:', hl):
        return "meta_records"
    if '"string_map_data"' in hl or '"string_list_data"' in hl or '"label_values"' in hl:
        return "meta_records"
    if hl.lstrip().startswith("[") and '"timestamp"' in hl and ('"post"' in hl or '"attachments"' in hl) \
            and '"data"' in hl:
        return "meta_posts"
    if hl.lstrip().startswith("[") and '"media"' in hl and '"creation_timestamp"' in hl and '"uri"' in hl:
        return "meta_posts"
    return None


_HTML_BLOCK = re.compile(r'class="[^"]*\b_a6-g\b|class="message_header"|class="pam _3-95')


def detect_html(name: str, hl: str) -> Optional[str]:
    if not _HTML_BLOCK.search(hl):
        return None
    low = (name or "").lower()
    if re.search(r"message_\d+\.html?$", low) or 'class="message_header"' in hl:
        return "meta_html_messages"
    return "meta_html_records"


def platform_of(hl: str) -> tuple[str, str]:
    """Instagram and Facebook use the same layouts; decide by export paths, links and record style."""
    if re.search(r"your_instagram_activity|instagram\.com|string_map_data|string_list_data|media_list_data", hl):
        return "Instagram", "Instagram markers in the content (export paths, instagram.com links, record layout)"
    if re.search(r"your_activity_across_facebook|your_facebook_activity|facebook\.com|magic_words|_v2\"", hl):
        return "Facebook", "Facebook / Messenger markers in the content (export paths, links, record layout)"
    return "Facebook", "assumed Facebook / Messenger (layout shared with Instagram; no distinguishing marker)"


# ====================================================================== messages (JSON, streamed)
def _uris(m: dict) -> list[str]:
    out = []
    for k in ATTACH_KEYS:
        for x in m.get(k) or []:
            if isinstance(x, dict) and x.get("uri"):
                out.append(str(x["uri"]))
    for k in ("sticker", "audio"):
        if isinstance(m.get(k), dict) and m[k].get("uri"):
            out.append(str(m[k]["uri"]))
    return out


def messages_json(f, platform: str, limit: int) -> dict:
    participants: list[str] = []
    title = None
    thread = None
    msgs: list[dict] = []
    for key, v, el in iter_json(f):
        if key == "participants" and el:
            n = fix_mojibake(v.get("name") if isinstance(v, dict) else str(v))
            if n and n not in participants:
                participants.append(n)
        elif key == "messages" and el and isinstance(v, dict) and len(msgs) < limit:
            msgs.append(fix_tree(v))
        elif key in ("title", "threadName") and not el:
            title = fix_mojibake(str(v)) if v else title
        elif key == "thread_path" and not el:
            thread = str(v)
    chat = title or ", ".join(participants) or thread or "(thread)"
    arts, comms, lines = [], [], []
    for i, m in enumerate(reversed(msgs)):             # exports list newest first
        sender = m.get("sender_name") or m.get("senderName") or "(unknown)"
        ts = num_ts(m.get("timestamp_ms") if m.get("timestamp_ms") is not None else m.get("timestamp"))
        text = m.get("content") if m.get("content") is not None else m.get("text")
        text = text if isinstance(text, str) else ""
        extra = {"attachments": _uris(m), "chat_type": "group" if len(participants) > 2 else "direct",
                 "thread_path": thread}
        if isinstance(m.get("share"), dict):
            extra["link"] = m["share"].get("link")
            extra["share_text"] = m["share"].get("share_text")
        if m.get("reactions"):
            extra["reactions"] = [f"{r.get('actor')}: {r.get('reaction')}" for r in m["reactions"] if isinstance(r, dict)]
        if m.get("is_unsent") or m.get("isUnsent"):
            extra["unsent"] = True
        if m.get("call_duration") is not None:
            extra["call_duration_s"] = m.get("call_duration")
        if m.get("type") and m.get("type") not in ("Generic", "text"):
            extra["message_type"] = m.get("type")
        idx = len(arts)
        arts.append(msg_art(platform, chat, sender, text, ts, f"messages:{thread or chat};n={i}", **extra))
        comm_fanout(comms, "chat", sender, participants, ts, idx, chat)
        lines.append(f"{sender}: {text}" + (f" [{len(extra['attachments'])} attachment(s)]" if extra["attachments"] else ""))
    return result(platform, "messages", arts, comms, [f"Chat: {chat}", "Participants: " + ", ".join(participants)]
                  + lines, {"chat": chat, "participants": participants, "messages": len(arts),
                            "thread_path": thread})


# ====================================================================== HTML
_TAG = re.compile(r"<[^>]+>")


def _txt(s: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>|</div>|</p>|</li>|</tr>|</td>", "\n", s)
    s = _html.unescape(_TAG.sub(" ", s))
    return "\n".join(" ".join(x.split()) for x in s.splitlines() if x.strip())


def _blocks(text: str):
    """(header, body_html, date) for each record block of a Meta HTML export (new and old layouts)."""
    parts = re.split(r'(?=<div class="[^"]*\b_a6-g\b[^"]*")', text)
    if len(parts) > 1:
        for p in parts[1:]:
            h = re.search(r'<div class="[^"]*\b(?:_a6-h|_2pim)\b[^"]*">(.*?)</div>', p, re.S)
            b = re.search(r'<div class="[^"]*\b(?:_a6-p|_2pin)\b[^"]*">(.*)', p, re.S)
            d = re.search(r'<div class="[^"]*\b(?:_a6-o|_3-94)\b[^"]*">(.*?)</div>', p, re.S)
            body = b.group(1) if b else ""
            if d and b:
                body = body[: max(0, body.find(d.group(0)) if d.group(0) in body else len(body))]
            yield _txt(h.group(1)) if h else "", body, _txt(d.group(1)) if d else ""
        return
    for m in re.finditer(r'<div class="message_header"><span class="user">(.*?)</span><span class="meta">(.*?)</span>'
                         r'</div></div>\s*<p>(.*?)</p>', text, re.S):
        yield _txt(m.group(1)), m.group(3), _txt(m.group(2))


def messages_html(text: str, platform: str, limit: int) -> dict:
    tm = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
    chat = _txt(tm.group(1)) if tm else "(thread)"
    rows = []
    for sender, body, date in _blocks(text):
        if len(rows) >= limit:
            break
        uris = re.findall(r'(?:src|href)="([^"]+\.(?:jpe?g|png|gif|webp|mp4|mov|m4a|aac|mp3|pdf|docx?))"', body, re.I)
        ts, basis = parse_ts(date)
        rows.append((sender or "(unknown)", _txt(body), ts, basis, date, uris))
    rows.reverse()                                   # newest first in the export
    senders = []
    for r in rows:
        if r[0] not in senders:
            senders.append(r[0])
    arts, comms, lines = [], [], []
    for i, (sender, body, ts, basis, date, uris) in enumerate(rows):
        idx = len(arts)
        arts.append(msg_art(platform, chat, sender, body, ts, f"html-messages:{chat};n={i}", attachments=uris,
                            time_basis=basis or None, ts_raw=date, chat_type="group" if len(senders) > 2 else None))
        comm_fanout(comms, "chat", sender, senders, ts, idx, chat)
        lines.append(f"[{date}] {sender}: {body}")
    return result(platform, "messages (HTML)", arts, comms, [f"Chat: {chat}"] + lines,
                  {"chat": chat, "participants": senders, "messages": len(arts),
                   "time_note": "HTML export times are as displayed (zone as recorded in the text)"})


def records_html(text: str, name: str, platform: str, limit: int) -> Optional[dict]:
    """Meta HTML account pages: blocks with an IP address become account.login records; others are not claimed."""
    arts, lines = [], []
    for head, body, date in _blocks(text):
        b = _txt(body)
        ips = [x for x in re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}\b", b, re.I)
               if is_ip(x)]
        if not ips or len(arts) >= limit:
            continue
        ts, basis = parse_ts(date)
        ua = next((ln for ln in b.splitlines() if is_ua(ln)), None)
        arts.append(art("account.login", ts, f"{head or 'Account activity'} · {ips[0]}",
                        {"action": head, "ip": ips[0], "user_agent": ua, "raw": clip(b, 600), "ts_raw": date,
                         "time_basis": basis}, f"html:{name};n={len(arts)}", platform))
        lines.append(f"{date} {head} {ips[0]} {ua or ''}")
    if not arts:
        return None
    return result(platform, "account activity (HTML)", arts, None, lines)


# ====================================================================== account records (JSON)
def _smd_values(rec: dict) -> dict:
    """Instagram string_map_data -> {label: (value, ts)} (labels are localised; classify by value)."""
    out = {}
    for k, v in (rec.get("string_map_data") or {}).items():
        if isinstance(v, dict):
            out[k] = (v.get("value"), num_ts(v.get("timestamp")) if v.get("timestamp") else None, v.get("href"))
    for lv in rec.get("label_values") or []:          # 2024 Facebook layout: [{"label", "value" | "href"}]
        if isinstance(lv, dict) and lv.get("label") and (lv.get("value") or lv.get("href")):
            out[str(lv["label"])] = (lv.get("value") or lv.get("href"), None, lv.get("href"))
    if rec.get("timestamp") and "label_values" in rec:
        out["timestamp"] = ("", num_ts(rec["timestamp"]), None)
    return out


def _ig_classify(vals: dict) -> dict:
    d: dict = {"fields": {}}
    ts = None
    for label, (val, t, href) in vals.items():
        if t and not ts:
            ts = t
        if val in (None, ""):
            continue
        d["fields"][label] = val
        if is_ip(val) and "ip" not in d:
            d["ip"] = val
        elif is_ua(val) and "user_agent" not in d:
            d["user_agent"] = val
        elif EMAIL_RE.fullmatch(str(val)) and "email" not in d:
            d["email"] = val
        elif re.fullmatch(r"\+?\d[\d \-]{7,}\d", str(val)) and "phone" not in d:
            d["phone"] = val
        if href and "href" not in d:
            d["href"] = href
    if not d["fields"]:
        d.pop("fields")
    return {"ts": ts, **d}


def _kind_of_key(key: str) -> Optional[str]:
    k = key.lower()
    if re.search(r"login|logout|session|account_activity|accesses|used_ip|recognized_devices|devices", k):
        return "login"
    if "search" in k:
        return "search"
    if re.search(r"friend|follow|relationship|blocked|close_friends|restricted", k):
        return "connection"
    if "comment" in k:
        return "comment"
    if re.search(r"profile_user|profile_v2|personal_information|account_information", k):
        return "profile"
    if re.search(r"contact|address_book", k):
        return "contact"
    if re.search(r"location|based_in", k):
        return "location"
    if re.search(r"post|media", k):
        return "post"
    return None


def records_json(obj, name: str, platform: str, limit: int) -> Optional[dict]:
    obj = fix_tree(obj)
    arts: list = []
    lines: list = []
    groups: list = []
    if isinstance(obj, list):
        stem = re.sub(r"(_\d+)?\.json$", "", (name or "").lower())
        groups.append((stem or "records", obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            groups.append((k, v))
    for key, val in groups:
        kind = _kind_of_key(key)
        if key == "profile_v2" and isinstance(val, dict):
            _fb_profile(val, arts, platform)
            continue
        if key == "address_book_v2" and isinstance(val, dict):
            val = val.get("address_book") or []
        if key in ("primary_location_v2", "last_location_v2") and isinstance(val, dict):
            _fb_location(val, arts, platform, key)
            continue
        recs = val if isinstance(val, list) else [val] if isinstance(val, dict) else []
        for i, r in enumerate(recs):
            if len(arts) >= limit:
                break
            if not isinstance(r, dict):
                continue
            _record(kind, key, i, r, arts, platform)
    if not arts:
        return None
    for a in arts:
        lines.append(f"{a['title']}")
    kinds = sorted({a["type"] for a in arts})
    return result(platform, "account records", arts, None, lines, {"record_types": kinds, "file_kind": name})


def _record(kind, key, i, r, arts, platform):
    loc = f"{key};n={i}"
    if "string_map_data" in r or "string_list_data" in r or "label_values" in r:
        d = _ig_classify(_smd_values(r))
        sld = [x for x in r.get("string_list_data") or [] if isinstance(x, dict)]
        if sld:
            x = sld[0]
            d.setdefault("value", x.get("value"))
            d.setdefault("href", x.get("href"))
            d["ts"] = d.get("ts") or num_ts(x.get("timestamp"))
        if r.get("title") and not d.get("value"):
            d["value"] = r["title"]
        ts = d.pop("ts", None)
        if kind == "login" or d.get("ip"):
            arts.append(art("account.login", ts, f"{key.replace('_', ' ')} · {d.get('ip') or ''}",
                            {"action": key, **d}, loc, platform))
        elif kind == "search":
            q = d.get("value") or next(iter((d.get("fields") or {}).values()), "")
            arts.append(art("social.search", ts, f"Search: {q}", {"query": q, **d}, loc, platform))
        elif kind == "connection":
            who = d.get("value") or next(iter((d.get("fields") or {}).values()), "")
            arts.append(art("social.connection", ts, f"{key.replace('_', ' ')}: {who}",
                            {"relation": key, "name": who, **d}, loc, platform))
        elif kind == "comment":
            txt = next(iter((d.get("fields") or {}).values()), "")
            arts.append(art("social.comment", ts, f"Comment: {clip(txt, 120)}", {"text": txt, **d}, loc, platform))
        elif kind == "profile":
            f = d.get("fields") or {}
            arts.append(art("social.account", ts, f"{platform} profile",
                            {"source": key, "username": _pick_username(f), "email": d.get("email"),
                             "phone": d.get("phone"), **d}, loc, platform))
        elif kind == "contact":
            f = d.get("fields") or {}
            arts.append(art("contact", ts, "Synced contact: " + " ".join(str(v) for v in f.values())[:120],
                            {"name": " ".join(str(v) for v in list(f.values())[:2]), "phones": [d["phone"]] if
                             d.get("phone") else [], "emails": [d["email"]] if d.get("email") else [], "app": platform,
                             **d}, loc, platform))
        else:
            txt = "; ".join(f"{k}: {v}" for k, v in (d.get("fields") or {}).items())
            if txt:
                arts.append(art("social.post" if kind == "post" else "social.record", ts, clip(txt, 200),
                                {"section": key, **d}, loc, platform))
        return
    # ---- Facebook *_v2 records
    ts = num_ts(first(r, "timestamp", "created_timestamp", "creation_timestamp", "time", "updated_timestamp"))
    if kind == "login" or r.get("ip_address") or r.get("ip"):
        ip = first(r, "ip_address", "ip")
        arts.append(art("account.login", ts, f"{r.get('action') or key.replace('_', ' ')} · {ip or ''}",
                        {"action": r.get("action") or key, "ip": ip, "user_agent": r.get("user_agent"),
                         "cookie": first(r, "datr_cookie", "cookie"), "device": first(r, "device", "name"),
                         "site": first(r, "site", "site_name", "app"),
                         "place": ", ".join(str(r[k]) for k in ("city", "region", "country", "location") if r.get(k))},
                        loc, platform))
    elif kind == "search":
        q = _fb_text(r) or r.get("title")
        arts.append(art("social.search", ts, f"Search: {q}", {"query": q}, loc, platform))
    elif kind == "connection":
        who = first(r, "name", "title")
        arts.append(art("social.connection", ts, f"{key.replace('_v2', '').replace('_', ' ')}: {who}",
                        {"relation": key.replace("_v2", ""), "name": who, "contact_info": r.get("contact_info")},
                        loc, platform))
    elif kind == "comment":
        c = next((x.get("comment") for x in r.get("data") or [] if isinstance(x, dict) and x.get("comment")), {})
        txt = c.get("comment") if isinstance(c, dict) else None
        arts.append(art("social.comment", ts, f"Comment: {clip(txt or r.get('title'), 120)}",
                        {"text": txt, "author": c.get("author") if isinstance(c, dict) else None,
                         "context": r.get("title")}, loc, platform))
    elif kind == "contact":
        nums = [x.get("contact_point") for x in r.get("details") or [] if isinstance(x, dict)]
        arts.append(art("contact", ts, f"Address book: {r.get('name')}",
                        {"name": r.get("name"), "phones": [n for n in nums if n and "@" not in n],
                         "emails": [n for n in nums if n and "@" in n], "app": platform}, loc, platform))
    elif kind == "location":
        ll = latlng(r.get("coordinate") or r)
        if ll:
            arts.append(_gps(ll, ts, r.get("name"), key, loc, platform))
    else:
        txt = _fb_text(r)
        if txt or r.get("title"):
            arts.append(art("social.post" if kind == "post" else "social.record", ts, clip(txt or r.get("title"), 200),
                            {"text": txt, "context": r.get("title"), "section": key}, loc, platform))


def _pick_username(f: dict):
    for k, v in f.items():
        if re.search(r"user|benutzer|usuario|utilisateur|उपयोगकर्ता", k, re.I) and isinstance(v, str):
            return v
    return None


def _fb_text(r: dict) -> Optional[str]:
    for x in r.get("data") or []:
        if isinstance(x, dict):
            for k in ("post", "text", "comment"):
                if isinstance(x.get(k), str):
                    return x[k]
    for a in r.get("attachments") or []:
        for x in (a.get("data") or []) if isinstance(a, dict) else []:
            if isinstance(x, dict) and isinstance(x.get("text"), str):
                return x["text"]
    return None


def _gps(ll, ts, label, key, loc, platform) -> dict:
    return art("media.gps", ts, f"{platform} location{(': ' + label) if label else ''}",
               {"lat": ll[0], "lon": ll[1], "label": label, "source": key}, loc, platform)


def _fb_profile(p: dict, arts: list, platform: str) -> None:
    name = p.get("name", {}).get("full_name") if isinstance(p.get("name"), dict) else p.get("name")
    emails = p.get("emails") or {}
    em = (emails.get("emails") or []) + (emails.get("previous_emails") or []) if isinstance(emails, dict) else []
    phones = [x.get("phone_number") for x in p.get("phone_numbers") or [] if isinstance(x, dict)]
    bd = p.get("birthday")
    if isinstance(bd, dict):
        bd = "-".join(str(bd.get(k)) for k in ("year", "month", "day") if bd.get(k))
    city = (p.get("current_city") or {}).get("name") if isinstance(p.get("current_city"), dict) else None
    hometown = (p.get("hometown") or {}).get("name") if isinstance(p.get("hometown"), dict) else None
    ts = num_ts(p.get("registration_timestamp"))
    arts.append(art("social.account", ts, f"{platform} profile: {name or ''}",
                    {"name": name, "username": p.get("username"), "emails": em, "phones": [x for x in phones if x],
                     "birthday": bd, "gender": (p.get("gender") or {}).get("gender_option")
                     if isinstance(p.get("gender"), dict) else p.get("gender"),
                     "city": city, "hometown": hometown, "registered": ts and _iso(ts),
                     "profile_uri": p.get("profile_uri"), "source": "profile_v2"}, "profile_v2", platform))


def _fb_location(v: dict, arts: list, platform: str, key: str) -> None:
    ll = latlng(v.get("coordinate") or v)
    if ll:
        arts.append(_gps(ll, num_ts(v.get("time")), v.get("name"), key, key, platform))
        return
    pairs = v.get("city_region_pairs") or []
    if pairs:
        arts.append(art("social.record", None, f"Primary location: {pairs}", {"section": key, "value": pairs,
                                                                               "zipcode": v.get("zipcode")},
                        key, platform))


def _iso(ts):
    from ._common import iso
    return iso(ts)


# ====================================================================== posts (top-level list)
def posts_json(obj, name: str, platform: str, limit: int) -> Optional[dict]:
    obj = fix_tree(obj)
    if not isinstance(obj, list):
        return None
    arts, lines = [], []
    for i, p in enumerate(obj):
        if len(arts) >= limit or not isinstance(p, dict):
            continue
        ts = num_ts(first(p, "timestamp", "creation_timestamp"))
        media = []
        geo = None
        for m in (p.get("media") or []) + [x.get("media") for a in p.get("attachments") or [] if isinstance(a, dict)
                                            for x in a.get("data") or [] if isinstance(x, dict) and x.get("media")]:
            if not isinstance(m, dict):
                continue
            if m.get("uri"):
                media.append(m["uri"])
            ts = ts or num_ts(m.get("creation_timestamp"))
            for ex in _exif_list(m):
                g = latlng(ex)
                if g and not geo:
                    geo = g
        txt = _fb_text(p) or p.get("title") or ""
        arts.append(art("social.post", ts, f"Post: {clip(txt, 120)}" if txt else f"Post ({len(media)} media)",
                        {"text": txt, "attachments": media, "lat": geo[0] if geo else None,
                         "lon": geo[1] if geo else None}, f"posts:{name};n={i}", platform))
        if geo:
            arts.append(_gps(geo, ts, "post media EXIF", "post", f"posts:{name};n={i};gps", platform))
        lines.append(txt)
    if not arts:
        return None
    return result(platform, "posts", arts, None, lines)


def _exif_list(m: dict) -> list:
    md = m.get("media_metadata") or {}
    out = []
    for k in ("photo_metadata", "video_metadata"):
        v = md.get(k) if isinstance(md, dict) else None
        if isinstance(v, dict):
            out += [x for x in v.get("exif_data") or [] if isinstance(x, dict)]
    return out


def ts_fallback(v):
    return ts_of(v)
